"""The send lock on a filling agent's tab (ADR 0011): ApplAI knows each agent's tab and whether the
extension locked it, and lifts it at final validation; the guard the extension runs in every page
(extension/lock.js) cancels every send in a locked tab, clicked in Chromium as Claude in Chrome
clicks, on a fictional form at example.org."""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from playwright.sync_api import Browser, Route
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.app import create_app
from applai.cv import run_in_chromium
from applai.database import open_database
from applai.models import Application, Offer

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
FORM = "https://jobs.example.org/brindille-logistique/chef-de-quai/apply"
EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
LOCK_JS = Path(__file__).parents[1] / "extension" / "lock.js"
TAB, NEXT_TAB = 102, 205


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    write_profile_without_cv_sources(tmp_path)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    eng = open_database(tmp_path)
    yield eng
    eng.dispose()


@pytest.fixture
def client(tmp_path: Path, engine: Engine) -> Iterator[TestClient]:
    app = create_app(tmp_path, frontend_dir=tmp_path / "none", clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1", headers=EXTENSION) as test_client:
        yield test_client


def _app(engine: Engine, state: str, **columns: Any) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1, url=f"https://jobs.example.org/brindille-logistique/{uuid4()}",
            title="Chef de quai", company="Brindille Logistique", state="accepted",
        )  # fmt: skip
        session.add(offer)
        session.flush()
        columns.setdefault("review_problems", [])
        app = Application(user_id=1, offer_id=offer.id, state=state, form_url=FORM, **columns)
        session.add(app)
        session.flush()
        return app.id


def _stored(engine: Engine, app_id: int) -> tuple[str, str | None]:
    with Session(engine) as session:
        app = session.get_one(Application, app_id)
        return app.state, app.fill_error


def _lock(client: TestClient, app_id: int, tab: int = TAB, then: str = "") -> int:
    return client.post(f"/api/browser/locks/{app_id}{then}", json={"tab_id": tab}).status_code


def test_applai_lists_the_tab_the_hook_posts_as_locked_and_whether_it_is_set(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "answers_checked")
    _app(engine, "answers_checked")  # an application with no agent's tab is not listed

    assert _lock(client, app_id) == 204
    pending = client.get("/api/browser/locks").json()
    assert client.get(f"/api/browser/locks/{app_id}").json() == {"status": "pending", "tab_id": TAB}
    assert _lock(client, app_id, then="/set") == 204

    assert pending == [{"application_id": app_id, "tab_id": TAB, "set": False}]
    assert client.get("/api/browser/locks").json() == [
        {"application_id": app_id, "tab_id": TAB, "set": True}
    ]
    assert client.get(f"/api/browser/locks/{app_id}").json() == {"status": "set", "tab_id": TAB}


def test_final_validation_lifts_the_lock_and_the_send_authorization_is_served_to_send(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "reviewed")
    assert _lock(client, app_id) == 204
    assert _lock(client, app_id, then="/set") == 204

    done = client.post(  # from ApplAI's own page
        f"/api/applications/{app_id}/validate-and-authorize",
        json={"state": "reviewed"},
        headers={"Origin": "http://127.0.0.1"},
    )

    assert done.status_code == 204
    assert client.get("/api/browser/locks").json() == []
    assert client.get(f"/api/browser/locks/{app_id}").json()["status"] == "lifted"
    assert client.get("/api/browser/sends").json() == [{"application_id": app_id, "url": FORM}]
    assert _lock(client, app_id) == 409  # a lifted application's agent takes no lock again


def test_a_lock_that_cannot_be_set_is_recorded_on_the_application_and_a_retry_locks_again(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "answers_checked")
    assert _lock(client, app_id) == 204

    assert _lock(client, app_id, then="/failure") == 204

    assert _stored(engine, app_id) == ("answers_checked", "fill_lock_failed")
    assert client.get("/api/browser/locks").json() == []
    assert client.get(f"/api/browser/locks/{app_id}").json() == {"status": "failed", "tab_id": None}
    assert _lock(client, app_id, then="/failure") == 409  # reported twice: recorded once
    assert _lock(client, app_id, then="/set") == 409  # the ended lock is never set

    assert _lock(client, app_id, NEXT_TAB) == 204  # the next run's tab
    assert _stored(engine, app_id) == ("answers_checked", None)
    assert client.get("/api/browser/locks").json() == [
        {"application_id": app_id, "tab_id": NEXT_TAB, "set": False}
    ]


def test_a_report_about_another_tab_than_the_locked_one_changes_nothing(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "answers_checked")
    assert _lock(client, app_id) == 204
    assert _lock(client, app_id, NEXT_TAB) == 204  # replaced: TAB's reports are stale

    assert _lock(client, app_id, TAB, then="/set") == 409
    assert _lock(client, app_id, TAB, then="/failure") == 409

    assert _stored(engine, app_id) == ("answers_checked", None)
    assert client.get(f"/api/browser/locks/{app_id}").json() == {
        "status": "pending",
        "tab_id": NEXT_TAB,
    }


def test_the_lock_routes_validate_their_request_and_refuse_a_web_page(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "answers_checked")
    foreign = _app(engine, "answers_checked")
    with Session(engine) as session, session.begin():
        session.get_one(Application, foreign).user_id = 2

    assert client.post(f"/api/browser/locks/{app_id}", json={"tab_id": True}).status_code == 422
    assert client.post(f"/api/browser/locks/{app_id}", json={"tab_id": -1}).status_code == 422
    assert client.post(f"/api/browser/locks/{app_id}", json={}).status_code == 422
    assert _lock(client, foreign) == 404
    assert _lock(client, 999) == 404
    page = {"Origin": "https://jobs.example.org"}
    refused = client.post(f"/api/browser/locks/{app_id}", json={"tab_id": TAB}, headers=page)
    assert refused.status_code == 403
    assert client.get("/api/browser/locks").json() == []


# A fictional ATS's form at example.org, in two pages: « Suivant » loads page 2, whose send controls
# post the application through fetch, on click or on submit, as a site's own script does.
PAGE_1 = """<!doctype html><title>Brindille Logistique</title>
<form><label>Nom <input name="nom"></label>
<button type="button" onclick="location.href = '/apply/2'">Suivant</button></form>"""
PAGE_2 = """<!doctype html><title>Brindille Logistique</title>
<label>Ville <select id="ville" onclick="this.dataset.opened = 'yes'">
<option>Lyon</option><option>Lille</option></select></label>
<form id="apply" action="/apply/send" method="post"><input name="nom" value="Jeanne Exemple">
<button type="submit">Envoyer ma candidature</button></form>
<div role="button" id="js-send" onclick="fetch('/apply/send', {method: 'POST', body: 'cv'})">
<span>Postuler</span></div>
<button id="next" type="button" onclick="document.title = 'Page 3'">Suivant</button>
<script>
document.getElementById("apply").addEventListener("submit", (event) => {
  event.preventDefault();
  fetch("/apply/send", {method: "POST", body: new FormData(event.target)});
});
</script>"""
LINKEDIN = """<!doctype html><title>LinkedIn</title>
<button id="easy" onclick="document.title = 'opened'"><span>Postuler</span></button>
<div role="dialog"><form><button id="send" type="button"
onclick="fetch('/apply/send', {method: 'POST'})">Envoyer la candidature</button></form>
<button id="submit" onclick="fetch('/apply/send', {method: 'POST'})">Submit application</button>
</div>"""


def _in_chromium(answer: str, steps: str, html: dict[str, str] | None = None) -> dict[str, Any]:
    """Run lock.js as the manifest does, at document_start in every page and frame, with the
    service worker's answer, then the steps as trusted clicks and keys; what the site received."""
    pages = html or {"/apply": PAGE_1, "/apply/2": PAGE_2}
    # Chrome gives a content script chrome.runtime; the page here plays the service worker.
    worker = f"globalThis.chrome = {{runtime: {{sendMessage: async () => ({answer})}}}};"
    script = worker + LOCK_JS.read_text(encoding="utf-8")

    def _run(browser: Browser) -> dict[str, Any]:
        posted: list[str] = []
        loaded: list[str] = []

        def serve(route: Route) -> None:
            path = route.request.url.removeprefix("https://jobs.example.org").split("?")[0]
            if route.request.method == "POST":
                posted.append(path)
                route.fulfill(status=200, body="Merci")
            else:
                loaded.append(path)
                route.fulfill(status=200, content_type="text/html", body=pages.get(path, "Merci"))

        context = browser.new_context()
        try:
            context.add_init_script(script=script)
            context.route("https://jobs.example.org/**", serve)
            page = context.new_page()
            page.goto("https://jobs.example.org/apply")
            done: dict[str, Any] = {}
            for step in steps.split(";"):
                kind, _, target = step.strip().partition(" ")
                if kind == "click":
                    page.click(target, timeout=2000)
                elif kind == "enter":
                    page.focus(target)
                    page.keyboard.press("Enter")
                elif kind == "wait":
                    page.wait_for_url(f"**{target}", timeout=5000)
                page.wait_for_timeout(150)
            done["title"] = page.title()
            done["opened"] = page.evaluate(
                "() => document.getElementById('ville')?.dataset.opened ?? null"
            )
            done["url"] = page.url.removeprefix("https://jobs.example.org")
            done["posted"], done["loaded"] = posted, loaded
            return done
        finally:
            context.close()

    return run_in_chromium(_run)


def test_a_locked_tab_cancels_every_send_after_each_navigation_and_nothing_is_posted():
    done = _in_chromium(
        "{locked: true}",
        "click button; wait /apply/2; click #js-send; click #js-send span;"
        " click #apply button; enter #apply button; enter input[name=nom]",
    )

    assert done["loaded"] == ["/apply", "/apply/2"]  # « Suivant » turned the page
    assert done["posted"] == []
    assert done["url"] == "/apply/2"


def test_clicks_that_do_not_send_still_work_in_a_locked_tab():
    done = _in_chromium("{locked: true}", "click button; wait /apply/2; click #ville; click #next")

    assert done["loaded"] == ["/apply", "/apply/2"]
    assert (done["opened"], done["title"]) == ("yes", "Page 3")
    assert done["posted"] == []


def test_a_tab_whose_lock_status_is_unknown_cancels_sends_until_the_worker_answers():
    # A service worker that never answers: the guard stays on.
    never = "new Promise(() => {})"
    done = _in_chromium(never, "click button; wait /apply/2; click #js-send; click #apply button")

    assert done["posted"] == []


def test_a_tab_the_worker_says_is_not_locked_sends_as_its_site_does():
    done = _in_chromium("{locked: false}", "click button; wait /apply/2; click #js-send")

    assert done["posted"] == ["/apply/send"]


def test_linkedin_easy_apply_s_first_postuler_opens_its_dialog_and_nothing_else_sends():
    host = "https://www.linkedin.com/jobs/view/4012345678/"
    # The same guard, on a LinkedIn page: Chromium is pointed there by a route, as at example.org.
    script = LOCK_JS.read_text(encoding="utf-8")
    worker = "globalThis.chrome = {runtime: {sendMessage: async () => ({locked: true})}};"

    def _run(browser: Browser) -> tuple[str, list[str]]:
        posted: list[str] = []

        def serve(route: Route) -> None:
            if route.request.method == "POST":
                posted.append(route.request.url)
            route.fulfill(status=200, content_type="text/html", body=LINKEDIN)

        context = browser.new_context()
        try:
            context.add_init_script(script=worker + script)
            context.route("https://www.linkedin.com/**", serve)
            page = context.new_page()
            page.goto(host)
            for target in ("#easy span", "#send", "#submit"):
                page.click(target, timeout=2000)
            page.wait_for_timeout(150)
            return page.title(), posted
        finally:
            context.close()

    title, posted = run_in_chromium(_run)

    assert title == "opened"
    assert posted == []
