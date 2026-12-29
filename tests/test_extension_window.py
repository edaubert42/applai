"""The extension's window (extension/popup.html, ADR 0014): on an offer page it shows the offer,
the language and the photo, and starts copilot; after the click it shows where the application
stands and the files that will be sent. The real popup runs in Chromium beside the real app on a
real database (the fixtures of test_copilot_choices); only chrome.* is stubbed."""

import json
import mimetypes
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from copilot_choice_pages import (
    DRAFTED,
    ENGLISH_PAGE,
    FIELDS,
    JUDGE_DOWN,
    PAGE,
    URL,
    application_of,
    copilot_application,
    draft_answers,
)
from copilot_choice_pages import data_dir as data_dir  # fixture
from copilot_pages import NO_COMPANY
from cv_tailoring import tailored_cv
from demo_cv import demo_cv_sources
from demo_profile import profile_without_cv_sources
from fastapi.testclient import TestClient
from helpers import EXTENSION_ID
from pivoine_filling import IDENTITY, filling_client
from playwright.sync_api import Page, Route
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, Usage
from applai.form.fill_queue import FORM_FILLER
from applai.models import Application, Label, Offer
from applai.orchestrator import Actor, ApplicationState, move
from applai.texts.pdf.printing import run_in_chromium

EXTENSION = Path(__file__).parents[1] / "extension"
APPLAI = "http://127.0.0.1:8000"
TAB = 812
START = "Remplir avec applAI"
ADJUST = "Ajuster les réponses"  # opens the side panel (panel.js)
FORM_PAGE = "https://jobs.lever.co/brightlake/4f2a-data-engineer/apply"
# chrome.* as the window uses it: the active tab (the test may move it), its page, session storage.
STUB = """
const kept = (key) => sessionStorage.getItem("s:" + key);
globalThis.chrome = {
  runtime: {getManifest: () => ({version: "9.9.9"}), sendMessage: async (message) =>
    sessionStorage.setItem("worker", JSON.stringify(message))},
  tabs: {query: async () => [{id: %(tab)d, url: sessionStorage.getItem("tabUrl") || %(url)s}],
    onActivated: {addListener: () => {}}},
  sidePanel: {open: async (options) => sessionStorage.setItem("panel", JSON.stringify(options))},
  scripting: {executeScript: async () => [{result: sessionStorage.getItem("tabHtml") || %(html)s}]},
  storage: {onChanged: {addListener: () => {}}, session: {
    get: async (key) => (kept(key) === null ? {} : {[key]: JSON.parse(kept(key))}),
    set: async (items) => Object.entries(items).forEach(
      ([key, value]) => sessionStorage.setItem("s:" + key, JSON.stringify(value))),
    remove: async (key) => sessionStorage.removeItem("s:" + key),
  }, local: {get: async (key) => JSON.parse(sessionStorage.getItem("local") ?? "{}")}},
};
"""


@dataclass
class Seen:
    """What the window asked applAI, in order, and the hosts it reached."""

    calls: list[tuple[str, str, Any, int]] = field(default_factory=list[tuple[str, str, Any, int]])
    hosts: set[str] = field(default_factory=set[str])

    def posts(self, path: str) -> list[Any]:
        return [body for method, p, body, _ in self.calls if (method, p) == ("POST", path)]


def _window[T](
    client: TestClient, act: Callable[[Page, Seen], T], url: str = URL, html: str = PAGE,
    offline: bool = False, edit: Callable[[str, bytes], bytes] | None = None,
    file: str = "popup.html",
) -> T:  # fmt: skip
    """Open the window (or the side panel, file) on the tab at url showing html, as Chrome does:
    served at applAI's own origin, its calls answered by the real app with the
    extension's Origin."""
    seen = Seen()

    def serve(route: Route) -> None:
        request, parts = route.request, urlsplit(route.request.url)
        seen.hosts.add(parts.netloc)
        if parts.path.startswith("/__popup/"):
            file = EXTENSION / parts.path.removeprefix("/__popup/")
            kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            route.fulfill(body=file.read_bytes(), content_type=kind)
        elif offline:
            route.abort()
        else:
            headers = {"Origin": f"chrome-extension://{EXTENSION_ID}",
                       "Content-Type": request.headers.get("content-type", "")}  # fmt: skip
            answer = client.request(request.method, f"{parts.path}?{parts.query}",
                                    content=request.post_data_buffer, headers=headers)  # fmt: skip
            body = request.post_data
            sent = json.loads(body) if body else None
            seen.calls.append((request.method, parts.path, sent, answer.status_code))
            content = edit(parts.path, answer.content) if edit else answer.content
            route.fulfill(status=answer.status_code, body=content,
                          content_type=answer.headers.get("content-type"))  # fmt: skip

    def run(browser: Any) -> T:
        context = browser.new_context(viewport={"width": 400, "height": 700})
        try:
            context.add_init_script(
                script=STUB % {"tab": TAB, "url": json.dumps(url), "html": json.dumps(html)}
            )
            context.route(f"{APPLAI}/**", serve)
            page = context.new_page()
            page.goto(f"{APPLAI}/__popup/{file}")
            return act(page, seen)
        finally:
            context.close()

    return run_in_chromium(run)


def _steps(page: Page) -> list[tuple[str, str | None]]:
    page.locator("ol.steps").wait_for()
    return [(li.inner_text(), li.get_attribute("data-state"))
            for li in page.locator("ol.steps li").all()]  # fmt: skip


def _start(page: Page) -> None:
    page.get_by_role("button", name=START).click()


def _counts(engine: Engine) -> list[int]:
    with Session(engine) as session:
        return [session.scalar(select(func.count()).select_from(m)) or 0
                for m in (Offer, Application, Label)]  # fmt: skip


def _set(engine: Engine, application_id: int, **values: Any) -> None:
    with Session(engine) as session, session.begin():
        for name, value in values.items():
            setattr(session.get_one(Application, application_id), name, value)


def test_french_detected_english_chosen_the_click_sends_the_choices_the_tab_and_its_page(
    engine: Engine, data_dir: Path
):
    def act(page: Page, seen: Seen) -> dict[str, Any]:
        page.get_by_role("button", name=START).wait_for()
        before = {"french": page.get_by_label("Français").is_checked(),
                  "english": page.get_by_label("English").is_checked(),
                  "auto": page.get_by_label("Auto", exact=True).is_checked(),
                  "note": page.get_by_text("Détectée dans l'offre").is_visible(),
                  "card": page.locator(".offer").inner_text()}  # fmt: skip
        calls_before = list(seen.calls)
        page.get_by_label("English").check()
        page.get_by_label("Avec").check()
        _start(page)
        page.locator("ol.steps").wait_for()
        worker = page.evaluate("JSON.parse(sessionStorage.getItem('worker'))")
        return {"before": before, "previewed": calls_before, "seen": seen, "worker": worker}

    with filling_client(data_dir) as client:
        done = _window(client, act)

    seen: Seen = done["seen"]
    assert done["before"]["french"] and not done["before"]["english"]
    assert done["before"]["auto"] and done["before"]["note"]
    assert "Data engineer" in done["before"]["card"] and "Brightlake" in done["before"]["card"]
    # The preview went first, with the page; nothing was created before the click.
    assert [(m, p) for m, p, _, _ in done["previewed"]] == [
        ("POST", "/api/browser/copilot/preview")
    ]
    assert seen.posts("/api/browser/copilot/preview")[0] == {"url": URL, "html": PAGE}
    assert seen.posts("/api/browser/copilot") == [
        {"url": URL, "html": PAGE, "tab_id": TAB, "language": "en", "photo": "with",
         "code_fill": True}]  # fmt: skip
    with Session(engine) as session:
        application = session.scalars(select(Application)).one()
    chosen = (application.copilot_language, application.copilot_photo, application.copilot_tab_id)
    assert chosen == ("en", "with", TAB)
    # The worker reads and fills the tab by code (code_fill.js): the start ran no form_reader.
    started = {"type": "applai-code-fill", "applicationId": application.id, "tabId": TAB}
    assert done["worker"] == started


@pytest.mark.parametrize(
    ("earlier", "url", "html", "title", "detail"),
    [
        ("sent", URL, PAGE, "Déjà envoyée", "Data engineer"),
        ("validated", f"{URL}-analyst", PAGE, "Plus de place chez Brightlake",
         "1 candidature sur 1 en 90 jours"),
        ("dropped", URL, PAGE, "Remplissage impossible", "Candidature abandonnée le"),
        (None, None, NO_COMPANY, "Pas d'offre détectée", "Ouvre la page d'une offre"),
    ],
)  # fmt: skip
def test_a_refusal_shows_at_once_in_one_french_block_with_no_button(
    engine: Engine, data_dir: Path, earlier: str | None, url: str | None, html: str,
    title: str, detail: str,
):  # fmt: skip
    (data_dir / "company_limits.yaml").write_text("- company: Brightlake\n  max: 1\n  days: 90\n")
    if earlier is not None and url is not None:  # another URL: another offer, another title
        job = "Data engineer" if url == URL else "Data analyst"
        copilot_application(engine, IDENTITY, None, url=url, state=earlier, title=job)
    before = _counts(engine)

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        page.locator(".refusal").wait_for()
        return {"blocks": page.locator(".refusal").all_inner_texts(), "seen": seen,
                "button": page.get_by_role("button", name=START).count()}  # fmt: skip

    with filling_client(data_dir) as client:
        done = _window(client, act, html=html)

    [block] = done["blocks"]
    assert title in block and detail in block
    assert done["button"] == 0
    assert done["seen"].posts("/api/browser/copilot") == []  # no click, no way to click
    assert _counts(engine) == before


def test_no_offer_detected_shows_the_scan_button_and_a_scan_found_shows_the_offer_card(
    engine: Engine, data_dir: Path
):
    def act(page: Page, seen: Seen) -> dict[str, Any]:
        page.get_by_role("button", name="Scanner l'offre").click()
        page.get_by_role("button", name=START).wait_for()
        return {"seen": seen, "card": page.locator(".offer").inner_text()}

    scanned = {"title": "Data engineer", "company": "Brightlake"}
    found = AgentResult(output={"offer": True, **scanned}, usage=Usage(model="claude-haiku-5-5"))
    with filling_client(data_dir, found) as client:
        done = _window(client, act, html=NO_COMPANY)

    page = {"url": URL, "html": NO_COMPANY}
    assert done["seen"].posts("/api/browser/copilot/read-offer") == [page]
    # The preview asked again with them: the offer card, and its button.
    assert done["seen"].posts("/api/browser/copilot/preview") == [page, page | scanned]
    assert "Data engineer" in done["card"] and "Brightlake" in done["card"]
    assert _counts(engine) == [0, 0, 0]


def test_a_click_refused_after_the_preview_shows_the_refusal_and_creates_nothing(
    engine: Engine, data_dir: Path
):
    def act(page: Page, seen: Seen) -> dict[str, Any]:
        page.get_by_role("button", name=START).wait_for()
        copilot_application(
            engine, IDENTITY, None, url=URL, state="sent"
        )  # sent meanwhile, elsewhere
        before = _counts(engine)
        _start(page)
        page.locator(".refusal").wait_for()
        return {"before": before, "block": page.locator(".refusal").inner_text(), "seen": seen,
                "button": page.get_by_role("button", name=START).count()}  # fmt: skip

    with filling_client(data_dir) as client:
        done = _window(client, act)

    assert "Déjà envoyée" in done["block"] and done["button"] == 0
    assert [c[3] for c in done["seen"].calls if c[1] == "/api/browser/copilot"] == [409]
    assert _counts(engine) == done["before"]  # no second application, no label


def test_a_start_that_cannot_reach_applai_says_so_and_the_button_starts_it_again(
    engine: Engine, data_dir: Path
):
    def act(page: Page, seen: Seen) -> dict[str, Any]:
        button = page.get_by_role("button", name=START)
        button.wait_for()
        before = _counts(engine)
        page.route(f"{APPLAI}/api/browser/copilot", lambda route: route.abort())  # applAI went away
        _start(page)
        page.get_by_text("applAI ne tourne pas").wait_for()
        failed = {"enabled": button.is_enabled(), "counts": _counts(engine)}
        page.unroute(f"{APPLAI}/api/browser/copilot")
        _start(page)
        return {"before": before, "failed": failed, "steps": _steps(page), "seen": seen}

    with filling_client(data_dir) as client:
        done = _window(client, act)

    assert done["failed"] == {"enabled": True, "counts": done["before"]}
    assert len(done["seen"].posts("/api/browser/copilot")) == 1  # the retry, sent once
    assert done["steps"][0][1] in ("running", "done")
    assert _counts(engine)[1] == done["before"][1] + 1  # one application, not two


@pytest.mark.parametrize(
    ("kept", "page", "greyed", "note", "chosen"),
    [("fr", PAGE, "English", "Pas de CV en anglais", "Français"),
     ("en", PAGE, "Français", "Pas de CV en français", "English")],
)  # fmt: skip
def test_a_language_with_no_cv_source_is_greyed_with_the_reason_and_cannot_be_chosen(
    data_dir: Path, kept: str, page: str, greyed: str, note: str, chosen: str
):
    (data_dir / "profile.yaml").write_text(profile_without_cv_sources())
    demo_cv_sources(data_dir, kept)

    def act(window: Page, seen: Seen) -> dict[str, Any]:
        window.get_by_role("button", name=START).wait_for()
        return {"disabled": window.get_by_label(greyed).is_disabled(),
                "note": window.get_by_text(note).is_visible(),
                "checked": window.get_by_label(chosen).is_checked()}  # fmt: skip

    with filling_client(data_dir) as client:
        done = _window(client, act, html=page)

    assert done == {"disabled": True, "note": True, "checked": True}


@pytest.mark.parametrize(
    ("state", "values", "steps", "buttons"),
    [
        ("created", {}, ["running", "waiting", "waiting", "waiting"], []),
        ("form_captured", {}, ["done", "running", "waiting", "waiting"], []),
        ("answers_checked", {}, ["done", "done", "running", "waiting"], [ADJUST]),
        ("filled", {}, ["done", "done", "done", "done"], [ADJUST]),
        ("created", {"form_agent_error": "timeout"}, ["error", "waiting", "waiting", "waiting"],
         ["Réessayer"]),
        ("form_captured", {"draft_error": "no profile"}, ["done", "error", "waiting", "waiting"],
         ["Réessayer"]),
        ("answers_checked", {"fill_error": "timeout"}, ["done", "done", "error", "waiting"],
         [ADJUST, "Réessayer", "Je finis à la main"]),
    ],
)  # fmt: skip
def test_after_the_click_each_step_is_done_running_waiting_or_failed_with_its_buttons(
    engine: Engine, data_dir: Path, state: str, values: dict[str, Any], steps: list[str],
    buttons: list[str],
):  # fmt: skip
    application_id = copilot_application(engine, FIELDS, "fr", "auto", state=state)
    _set(engine, application_id, **values)

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        shown = _steps(page)
        return {"steps": shown, "buttons": page.locator("#view button").all_inner_texts(),
                "sub": page.locator(".offer").inner_text(),
                "review": page.locator(".review").count()}  # fmt: skip

    with filling_client(data_dir) as client:
        done = _window(client, act)

    assert [text for text, _ in done["steps"]] == [
        "Lecture du formulaire", "Rédaction", "Remplissage",
        "Prêt : vérifie et envoie"]  # fmt: skip
    assert [s for _, s in done["steps"]] == steps
    assert done["buttons"] == buttons
    assert "Français · Photo auto" in done["sub"]
    assert done["review"] == 0  # filled before Review ran on copilot: none is shown


@pytest.mark.parametrize(
    ("plan", "steps", "said"),
    [([], ["done", "done", "error", "waiting"], True),
     ([{"field": 0, "value": "Jeanne"}, {"field": 1, "value": "Lyon"}],
      ["done", "done", "done", "done"], False)],
)  # fmt: skip
def test_a_fill_that_typed_nothing_is_said_and_the_remplissage_step_is_an_error(
    engine: Engine, data_dir: Path, plan: list[dict[str, Any]], steps: list[str], said: bool
):
    application_id = copilot_application(engine, FIELDS, "fr", "auto", state="filled")
    _set(engine, application_id, fill_plan=plan)

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        shown = _steps(page)
        return {"steps": [s for _, s in shown], "body": page.locator("body").inner_text()}

    with filling_client(data_dir) as client:
        done = _window(client, act)

    assert done["steps"] == steps
    assert ("Rien n'a été rempli" in done["body"]) is said
    assert ("remplis-le à la main" in done["body"]) is said
    assert "Le remplissage a échoué" not in done["body"]


@pytest.mark.parametrize("signing_in", [True, False])
def test_a_tab_on_a_sign_in_page_says_to_sign_in_in_this_tab(
    engine: Engine, data_dir: Path, signing_in: bool
):
    application_id = copilot_application(engine, [], "fr", state="created")
    _set(engine, application_id, copilot_sign_in_at=datetime(2026, 12, 18) if signing_in else None)

    def act(page: Page, seen: Seen) -> str:
        _steps(page)
        return page.locator("body").inner_text()

    with filling_client(data_dir) as client:
        shown = _window(client, act)

    assert ("Connecte-toi dans cet onglet" in shown) is signing_in


def test_a_row_no_option_of_the_site_holds_is_listed_with_the_labels_tried_in_plain_text(
    engine: Engine, data_dir: Path
):
    application_id = copilot_application(engine, FIELDS, "fr", state="answers_checked")
    plan = [
        {
            "field": 0,
            "label": "Degree",
            "kind": "choose",
            "value": ["Master of Science"],
            "alternatives": [["Masters"]],
        },
        {"field": 1, "label": "Field of Study", "kind": "choose", "value": ["Finance"]},
    ]
    _set(
        engine,
        application_id,
        fill_plan=plan,
        code_fill_reports={"1:0": "option_missing", "1:1": "held"},
    )

    def act(page: Page, seen: Seen) -> list[str]:
        _steps(page)
        page.locator(".missing").wait_for()
        return page.locator(".missing strong, .missing li").all_inner_texts()

    with filling_client(data_dir) as client:
        shown = _window(client, act)

    assert shown == [
        "Absent de ce site",
        "Degree : aucun de « Master of Science », « Masters » sur ce site",
    ]


# The tab of a filled form is closed: the window says it, and one click fills it in this tab.
def test_a_filled_form_whose_tab_is_closed_is_filled_again_from_the_window(
    engine: Engine, data_dir: Path
):
    plan = [{"field": 0, "label": "Prénom", "kind": "fill", "value": "Jeanne"}]
    application_id = copilot_application(engine, FIELDS, "fr", "auto", state="filled")
    _set(
        engine,
        application_id,
        fill_plan=plan,
        fill_count=1,
        copilot_tab_id=None,
        fill_error="fill_lock_failed",
        review_problems=[],
    )

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        before = [state for _, state in _steps(page)]
        said = page.get_by_text("L'onglet du formulaire est fermé").is_visible()
        buttons = page.locator("#view button").all_inner_texts()
        page.get_by_role("button", name=START).click()
        page.locator('.steps li[data-state="running"]').wait_for()
        return {
            "before": before,
            "said": said,
            "buttons": buttons,
            "reviews": page.locator(".review").count(),
            "after": [state for _, state in _steps(page)],
            "seen": seen,
        }

    with filling_client(data_dir) as client:
        done = _window(client, act)

    assert done["before"] == ["done", "done", "error", "waiting"] and done["said"]
    assert done["buttons"] == [ADJUST, START]  # nothing to finish by hand in a closed tab
    assert done["after"] == ["done", "done", "running", "waiting"]  # not ready to send yet
    assert done["reviews"] == 0  # the earlier fill's
    [click] = done["seen"].posts("/api/browser/copilot")
    assert (click["tab_id"], click["language"]) == (TAB, "fr")
    application = application_of(engine, application_id)
    assert (application.copilot_tab_id, application.fill_error) == (TAB, None)
    assert application.fill_again_at is not None


@pytest.mark.parametrize(
    ("action", "said"),
    [
        ("Réessayer", "applAI remplit cette candidature : réessaie quand il a fini."),
        ("Je finis à la main", "Réessaie dans un instant"),
    ],
)
def test_an_action_refused_while_the_filler_runs_is_said_and_nothing_moves_nor_is_duplicated(
    engine: Engine, data_dir: Path, action: str, said: str
):
    application_id = copilot_application(engine, FIELDS, "fr", "auto", state="answers_checked")
    _set(engine, application_id, fill_error="timeout")
    before = _counts(engine)

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        _steps(page)
        page.get_by_role("button", name=action).click()
        page.get_by_text(said).wait_for()
        return {"steps": _steps(page), "seen": seen}

    with (
        filling_client(data_dir) as client,
        client.app.state.watch.runner.lock(  # type: ignore[attr-defined]
            FORM_FILLER, application_id=application_id
        ),
    ):
        done = _window(client, act)

    assert [s for _, s in done["steps"]] == ["done", "done", "error", "waiting"]
    application = application_of(engine, application_id)
    assert (application.state, application.fill_error, application.copilot_by_hand_at) == (
        "answers_checked", "timeout", None)  # fmt: skip
    assert _counts(engine) == before


def test_reessayer_starts_the_same_application_again_with_the_choices_it_was_started_with(
    engine: Engine, data_dir: Path
):
    # No CV source, no letter field: the plan renders no PDF (Chromium is busy serving the window).
    (data_dir / "profile.yaml").write_text(profile_without_cv_sources())
    application_id = copilot_application(engine, IDENTITY, "en", "without", state="answers_checked")
    _set(engine, application_id, fill_error="timeout")
    before = _counts(engine)

    def act(page: Page, seen: Seen) -> Any:
        _steps(page)
        page.get_by_role("button", name="Réessayer").click()
        page.wait_for_timeout(500)
        return seen.posts("/api/browser/copilot")

    with filling_client(data_dir) as client:
        [retry] = _window(client, act)

    assert retry == {"url": URL, "html": PAGE, "tab_id": TAB, "language": "en", "photo": "without"}
    assert _counts(engine) == before  # the same offer and application, nothing new


def test_je_finis_a_la_main_records_it_and_the_window_says_the_candidate_finishes(
    engine: Engine, data_dir: Path
):
    application_id = copilot_application(engine, FIELDS, "fr", "auto", state="answers_checked")
    _set(engine, application_id, fill_error="timeout")

    def act(page: Page, seen: Seen) -> list[str]:
        _steps(page)
        page.get_by_role("button", name="Je finis à la main").click()
        page.get_by_text("Tu finis à la main").wait_for()
        return page.locator("#view button").all_inner_texts()

    with filling_client(data_dir) as client:
        buttons = _window(client, act)

    assert buttons == [ADJUST, "Réessayer"]
    assert application_of(engine, application_id).copilot_by_hand_at is not None


def test_ajuster_les_reponses_opens_the_side_panel_on_the_copilot_tab(
    engine: Engine, data_dir: Path
):
    copilot_application(engine, FIELDS, "fr", "auto", state="filled")

    def act(page: Page, seen: Seen) -> Any:
        _steps(page)
        page.get_by_role("button", name=ADJUST).click()
        page.wait_for_function("sessionStorage.getItem('panel') !== null")
        return page.evaluate("JSON.parse(sessionStorage.getItem('panel'))")

    with filling_client(data_dir) as client:
        assert _window(client, act) == {"tabId": TAB}


def test_a_send_not_confirmed_is_shown_and_je_lai_envoyee_records_the_send(
    engine: Engine, data_dir: Path
):
    application_id = copilot_application(engine, FIELDS, "fr", "auto", state="filled")
    _set(engine, application_id, send_read_error="not_read",
         copilot_send_unconfirmed_at=application_of(engine, application_id).updated_at)  # fmt: skip

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        _steps(page)
        shown = page.locator(".unconfirmed").inner_text()
        page.get_by_role("button", name="Je l'ai envoyée").click()
        page.get_by_text("Envoyée", exact=True).wait_for()
        return {"shown": shown, "buttons": page.locator("#view button").all_inner_texts()}

    with filling_client(data_dir) as client:
        done = _window(client, act)

    assert (
        "Envoi non confirmé" in done["shown"] and "corrections n'ont pas été lues" in done["shown"]
    )
    assert done["buttons"] == []
    application = application_of(engine, application_id)
    assert (application.state, application.copilot_send_unconfirmed_at) == ("sent", None)


@pytest.mark.parametrize(
    ("values", "said", "blocking", "buttons"),
    [
        ({}, ["Relecture en cours"], 0, []),
        ({"review_problems": []}, ["Relecture : rien à signaler"], 0, []),
        ({"review_problems": [
            {"severity": "warning", "field": "Ville", "message": "Ville à vérifier."},
            {"severity": "blocking", "field": "CV", "message": "cv_title_not_tailored"},
            {"severity": "blocking", "field": "Nom", "message": "unread_field:2"}]},
         ["Relecture : 3 problèmes",
          "CV : La ligne de titre du CV joint n'est pas adaptée à l'offre.",
          "Nom : page 2 : champ non lu, à remplir dans l'onglet",
          "Ville : Ville à vérifier."], 2, []),
        ({"review_error": "review: timeout"}, ["La relecture a échoué"], 0,
         ["Relancer la relecture"]),
    ],
)  # fmt: skip
def test_the_window_shows_review_running_clean_each_problem_blocking_first_or_failed(
    engine: Engine, data_dir: Path, values: dict[str, Any], said: list[str], blocking: int,
    buttons: list[str],
):  # fmt: skip
    application_id = copilot_application(engine, FIELDS, "fr", "auto", state="filled")
    _set(engine, application_id, fill_plan=[{"field": 0, "value": "Jeanne"}], fill_count=1,
         **values)  # fmt: skip

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        _steps(page)
        page.locator(".review").wait_for()
        shown = {"said": page.locator(".review strong, .review li").all_inner_texts(),
                 "blocking": page.locator(".review li.blocking").count(),
                 "buttons": page.locator(".review button").all_inner_texts()}  # fmt: skip
        if buttons:
            page.get_by_role("button", name=buttons[0]).click()
            page.wait_for_function("!document.querySelector('.review button')")
        return shown | {"seen": seen}

    clean = AgentResult(output={"problems": []}, usage=Usage(model="claude-sonnet-5-5"))
    with filling_client(data_dir, clean) as client:  # the retry's Review
        done = _window(client, act)

    assert done["said"] == said
    assert done["blocking"] == blocking
    assert done["buttons"] == buttons
    retried = [c for c in done["seen"].calls if c[1].endswith("/review")]
    assert [(c[0], c[3]) for c in retried] == ([("POST", 202)] if buttons else [])
    assert application_of(engine, application_id).review_error is None


def test_once_tailored_the_files_sent_are_listed_and_voir_opens_each_in_a_new_tab(
    engine: Engine, data_dir: Path
):
    application_id = copilot_application(engine, FIELDS, "en")
    draft_answers(engine, data_dir, application_id, DRAFTED, JUDGE_DOWN, tailored_cv())

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        page.get_by_text("Fichiers transmis").wait_for()
        names = page.locator(".file .name").all_inner_texts()
        with page.context.expect_page():
            page.get_by_role("link", name="Voir").first.click()
        for _ in range(20):  # the new tab asks for the PDF, which headless Chromium then downloads
            if any(call[1].endswith("/files/cv") for call in seen.calls):
                break
            page.wait_for_timeout(100)
        return {"names": names, "tabs": len(page.context.pages), "seen": seen}

    with filling_client(data_dir) as client:
        done = _window(client, act)

    assert done["names"] == ["CV_Jeanne_Dupont.pdf", "Cover_letter_Jeanne_Dupont.pdf"]
    assert done["tabs"] == 2  # the window's page and the new tab
    [file] = [c for c in done["seen"].calls if c[1].endswith("/files/cv")]
    assert (file[0], file[1], file[3]) == (
        "GET",
        f"/api/applications/{application_id}/files/cv",
        200,
    )


def test_a_cv_the_plan_does_not_attach_shows_under_cv_d_applai_with_voir_and_says_so(
    engine: Engine, data_dir: Path
):
    application_id = copilot_application(engine, FIELDS, "en")
    folder = data_dir / "applications" / str(application_id)
    folder.mkdir(parents=True)
    (folder / "cv.pdf").write_bytes(b"%PDF-1.7 rendered for the offer")  # no plan: nothing attached

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        page.get_by_text("CV d'applAI").wait_for()
        return {"headings": page.locator("h2").all_text_contents(),  # the style capitalises
                "kind": page.locator(".file .kind").all_inner_texts(),
                "voir": page.get_by_role("link", name="Voir").get_attribute("href")}  # fmt: skip

    with filling_client(data_dir) as client:
        done = _window(client, act)

    assert done["headings"] == ["CV d'applAI"]
    assert done["kind"] == ["CV non joint : le site garde le sien"]
    assert done["voir"] == f"{APPLAI}/api/applications/{application_id}/files/cv"


def test_a_long_file_name_is_cut_with_an_ellipsis_and_never_pushes_voir_out(
    engine: Engine, data_dir: Path
):
    application_id = copilot_application(engine, FIELDS, "en")
    draft_answers(engine, data_dir, application_id, DRAFTED, JUDGE_DOWN, tailored_cv())

    def longer(path: str, body: bytes) -> bytes:
        if path != "/api/browser/copilot":
            return body
        status = json.loads(body)
        for file in status["files"]:
            file["name"] = "Lettre_de_motivation_" + "Jeanne_Dupont_" * 20 + ".pdf"
        return json.dumps(status).encode()

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        page.get_by_text("Fichiers transmis").wait_for()
        row = page.locator(".file").first
        return {"row": row.bounding_box(), "voir": row.get_by_role("link").bounding_box(),
                "cut": row.locator(".name").evaluate(
                    "(e) => [getComputedStyle(e).textOverflow, e.scrollWidth > e.clientWidth]"),
                "page": page.evaluate("document.documentElement.scrollWidth <= innerWidth"),
                }  # fmt: skip

    with filling_client(data_dir) as client:
        done = _window(client, act, edit=longer)

    row, voir = done["row"], done["voir"]
    assert voir["x"] + voir["width"] <= row["x"] + row["width"]
    assert done["cut"] == ["ellipsis", True] and done["page"]


# The buttons and titles drawn over another one, and the buttons narrower than their words.
CROWDED = """() => {
  const all = [...document.querySelectorAll("#view :is(button, a, h2)")];
  const boxes = all.map((e) => e.getBoundingClientRect());
  const over = (a, b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1
    && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1;
  return all.filter((e, i) => boxes.some((box, j) => i !== j && over(boxes[i], box))
    || (!e.matches(".open") && e.scrollWidth > e.clientWidth + 1)).map((e) => e.textContent);
}"""


def test_the_side_panel_draws_no_row_over_another_and_no_button_narrower_than_its_words(
    engine: Engine, data_dir: Path
):
    application_id = copilot_application(engine, FIELDS, "fr")
    draft_answers(engine, data_dir, application_id, DRAFTED, JUDGE_DOWN, tailored_cv())

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        page.get_by_role("button", name="Joindre ici").first.wait_for()
        rows = [page.locator(".answers li").count(), page.locator(".file").count()]
        header = page.locator("header").inner_text().split()
        card = page.locator(".offer").inner_text().splitlines()
        # A click on the state under a question is a click on its row.
        note = page.evaluate("""() => {
          const box = document.querySelector(".answers li").getBoundingClientRect();
          return document.elementFromPoint(box.left + 30, box.bottom - 5).tagName;
        }""")
        crowded = {"overview": page.evaluate(CROWDED)}
        opened = {
            "cv": ".files button",
            "answer": ".answers button",
            "letter": ".answers >> nth=1 >> button",
        }
        for name, row in opened.items():
            page.locator(row).first.click()
            page.locator(".head").wait_for()
            crowded[name] = [*page.evaluate(CROWDED), *page.locator("header:visible").all()]
            # Each remark box shows where to type: its own border, or its frame's.
            borders = page.evaluate("""() => {
              const width = (e) => e && getComputedStyle(e).borderTopWidth;
              const boxes = [...document.querySelectorAll('.ask textarea')];
              return boxes.map((e) => [width(e), width(e.closest('.box, .send, .card'))]);
            }""")
            assert all("1px" in pair for pair in borders), name
            page.locator(".back").first.click()
            page.locator(".answers li").first.wait_for()
        page.get_by_role("button", name="Mes infos").click()
        page.locator(".infos-rows li").first.wait_for()
        titles = page.evaluate(
            "() => [...document.querySelectorAll('.infos h2')].map((h) =>"
            " h.nextElementSibling.getBoundingClientRect().top - h.getBoundingClientRect().bottom)"
        )
        return {
            "rows": rows,
            "header": header,
            "card": card,
            "note": note,
            "crowded": crowded | {"infos": page.evaluate(CROWDED)},
            "gaps": titles,
        }

    with filling_client(data_dir) as client:
        done = _window(client, act, file="panel.html")

    assert min(done["rows"]) >= 2  # an answer and the letter, the CV and the letter's PDF
    assert done["header"] == ["applAI", "copilote"]
    assert done["card"][1:] == ["Data engineer", "Brightlake", "CDI"]  # after its initials
    assert done["note"] == "BUTTON"
    assert done["crowded"] == {key: [] for key in done["crowded"]}
    assert done["gaps"] and min(done["gaps"]) >= 0  # no title over its first card


def test_the_side_panel_unlocks_the_send_of_a_tab_an_agent_filled(engine: Engine, data_dir: Path):
    """In the real app: the routes' answers are what the panel reads of an agent's tab."""
    application_id = copilot_application(engine, FIELDS, "en")
    draft_answers(engine, data_dir, application_id, DRAFTED, JUDGE_DOWN, tailored_cv())
    problem = {"severity": "blocking", "field": "Ville", "message": "required_empty"}
    with Session(engine) as session, session.begin():
        app = session.get_one(Application, application_id)
        app.copilot_at = app.copilot_tab_id = app.copilot_language = app.copilot_photo = None
        move(session, app, ApplicationState.FILLED, Actor.FILLING)
        move(session, app, ApplicationState.REVIEWED, Actor.REVIEW)
        app.review_problems, app.fill_count = [problem], 1
        app.lock_tab, app.lock_set_at = TAB, datetime(2026, 12, 7, 9, 0)

    def lock(page: Page, **more: Any) -> None:  # as the worker writes the tab's entry
        entry = {"applicationId": application_id, "reads": False, **more}
        kept = json.dumps({"send-locks": {str(TAB): entry}})
        page.evaluate("(kept) => sessionStorage.setItem('local', kept)", kept)

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        page.get_by_text("Aucune candidature d'applAI dans cet onglet.").wait_for()
        lock(page)
        page.reload()
        unlock = page.get_by_role("button", name="Reprendre la main")
        unlock.wait_for()
        locked = page.locator("#view").inner_text().splitlines()
        crowded = [*page.evaluate(CROWDED), *page.locator(".state:visible").all()]
        unlock.click()
        page.get_by_text("Déblocage…").wait_for()
        page.wait_for_function("() => sessionStorage.getItem('worker')")
        woken = json.loads(page.evaluate("() => sessionStorage.getItem('worker')"))
        lock(page, reads=True, copilot=True)
        page.get_by_text("Envoi débloqué").wait_for()
        page.locator(".answers li").first.wait_for()
        return {
            "locked": locked,
            "crowded": [*crowded, *page.evaluate(CROWDED)],
            "woken": woken,
            "posts": seen.posts(f"/api/browser/copilot/{application_id}/take-over"),
            "listed": ("GET", "/api/browser/locks") in [call[:2] for call in seen.calls],
        }

    with filling_client(data_dir) as client:
        done = _window(client, act, url=FORM_PAGE, file="panel.html")

    checks = "Envoi bloqué jusqu'à ta vérification : relis la page, puis reprends la main."
    assert checks in done["locked"]
    assert "Ville : Champ obligatoire vide." in done["locked"]
    assert (done["crowded"], done["listed"], done["posts"]) == ([], False, [{"tab_id": TAB}])
    assert done["woken"] == {"type": "applai-wake"}
    taken = application_of(engine, application_id)
    assert (taken.state, taken.copilot_tab_id) == ("filled", TAB)


def test_the_window_on_a_tab_an_agent_filled_says_its_send_is_locked_and_posts_nothing(
    engine: Engine, data_dir: Path
):
    """In the real app: the routes' answers are what the window reads of an agent's tab."""
    application_id = copilot_application(engine, FIELDS, "en")
    draft_answers(engine, data_dir, application_id, DRAFTED, JUDGE_DOWN, tailored_cv())
    with Session(engine) as session, session.begin():
        app = session.get_one(Application, application_id)
        app.copilot_at = app.copilot_tab_id = app.copilot_language = app.copilot_photo = None
        move(session, app, ApplicationState.FILLED, Actor.FILLING)
        move(session, app, ApplicationState.REVIEWED, Actor.REVIEW)
        app.review_problems, app.fill_count = [], 1
        app.lock_tab, app.lock_set_at = TAB, datetime(2026, 12, 7, 9, 0)
    kept = json.dumps({"send-locks": {str(TAB): {"applicationId": application_id}}})

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        page.evaluate("(kept) => sessionStorage.setItem('local', kept)", kept)
        page.reload()
        page.locator(".lock").wait_for()
        before = len(seen.calls)
        page.get_by_role("button", name="Ouvrir le panneau").click()
        return {
            "view": page.locator("#view").inner_text(),
            "buttons": page.locator("button").all_inner_texts(),
            "posts": [c for c in seen.calls[:before] if c[0] != "GET" and "/preview" not in c[1]],
            "panel": page.evaluate("JSON.parse(sessionStorage.getItem('panel'))"),
        }

    with filling_client(data_dir) as client:
        done = _window(client, act, url=FORM_PAGE, html="<form></form>")

    assert "Brightlake" in done["view"]
    assert (
        "Envoi bloqué jusqu'à ta vérification : relis la page, puis reprends la main."
        in done["view"]
    )
    assert (done["buttons"], done["posts"]) == (["Ouvrir le panneau"], [])
    assert done["panel"] == {"tabId": TAB}


def test_the_window_reopened_on_the_form_page_still_shows_the_application(
    engine: Engine, data_dir: Path
):
    def act(page: Page, seen: Seen) -> dict[str, Any]:
        page.get_by_role("button", name=START).wait_for()
        _start(page)
        _steps(page)
        # The filler took the tab to the form: another URL and page.
        page.evaluate("(url) => sessionStorage.setItem('tabUrl', url)", FORM_PAGE)
        page.evaluate("sessionStorage.setItem('tabHtml', '<form></form>')")
        before = len(seen.calls)
        page.reload()
        return {"steps": _steps(page), "calls": seen.calls[before:],
                "button": page.get_by_role("button", name=START).count()}  # fmt: skip

    with filling_client(data_dir) as client:
        done = _window(client, act)

    assert [s for _, s in done["steps"]] == ["running", "waiting", "waiting", "waiting"]
    assert done["button"] == 0
    assert [(m, p) for m, p, _, _ in done["calls"]] == [("GET", "/api/browser/copilot")]


def test_applai_not_running_says_so_in_one_line_in_place_of_connecte(data_dir: Path):
    def act(page: Page, seen: Seen) -> dict[str, Any]:
        page.get_by_text("applAI ne tourne pas").wait_for()
        return {"line": page.locator("header .state").inner_text(),
                "button": page.get_by_role("button", name=START).count(),
                "connected": page.get_by_text("Connecté").count()}  # fmt: skip

    with filling_client(data_dir) as client:
        done = _window(client, act, offline=True)

    assert done == {"line": "applAI ne tourne pas", "button": 0, "connected": 0}


def test_a_tab_that_is_not_a_web_page_says_to_open_an_offer_and_asks_nothing(data_dir: Path):
    def act(page: Page, seen: Seen) -> list[str]:
        page.get_by_text("Ouvre une offre").wait_for()
        return [p for _, p, _, _ in seen.calls]

    with filling_client(data_dir) as client:
        assert _window(client, act, url="chrome://extensions") == []


def test_the_window_uses_the_design_tokens_and_the_bundled_font_and_reaches_only_applai(
    data_dir: Path,
):
    def act(page: Page, seen: Seen) -> dict[str, Any]:
        page.get_by_role("button", name=START).wait_for()
        style = page.evaluate("""async () => {
            await document.fonts.load('600 16px Figtree');
            const of = (selector, name) => getComputedStyle(document.querySelector(selector))[name];
            return {font: of('body', 'fontFamily'), body: of('body', 'backgroundColor'),
                    card: of('.offer', 'backgroundColor'),
                    main: of('button.start', 'backgroundColor'),
                    loaded: document.fonts.check('600 16px Figtree'),
                    faces: [...document.fonts].map((f) => f.status)};
        }""")
        return {"style": style, "hosts": seen.hosts}

    with filling_client(data_dir) as client:
        done = _window(client, act)

    style = done["style"]
    assert style["font"].startswith("Figtree") and style["loaded"] and style["faces"] == ["loaded"]
    assert (style["body"], style["card"], style["main"]) == (
        "rgb(15, 16, 20)",
        "rgb(29, 32, 41)",
        "rgb(10, 108, 255)",
    )  # background, surface, primary
    assert done["hosts"] == {"127.0.0.1:8000"}  # no CDN, no other site


def test_an_english_page_is_detected_as_english(data_dir: Path):
    def act(page: Page, seen: Seen) -> tuple[bool, bool]:
        page.get_by_role("button", name=START).wait_for()
        return page.get_by_label("English").is_checked(), page.get_by_label("Français").is_checked()

    with filling_client(data_dir) as client:
        assert _window(client, act, html=ENGLISH_PAGE) == (True, False)


def test_the_popup_header_shows_the_applai_icon(engine: Engine, data_dir: Path):
    def act(page: Page, seen: Seen) -> int:
        mark = page.locator("header img.mark")
        mark.wait_for()
        return mark.evaluate("img => img.decode().then(() => img.naturalWidth)")

    with filling_client(data_dir) as client:
        assert _window(client, act) > 0


def test_every_icon_the_manifest_names_is_a_png_of_its_declared_size():
    manifest = json.loads((EXTENSION / "manifest.json").read_text())
    declared = [*manifest["icons"].items(), *manifest["action"]["default_icon"].items()]
    assert declared
    for size, name in declared:
        head = (EXTENSION / name).read_bytes()[:24]
        assert head[:8] == b"\x89PNG\r\n\x1a\n", name
        width, height = int.from_bytes(head[16:20]), int.from_bytes(head[20:24])
        assert (width, height) == (int(size), int(size)), name
