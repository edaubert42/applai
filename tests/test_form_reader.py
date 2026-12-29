"""Form capture in Chrome: a form the extension cannot read is read by the form_reader agent
through Claude in Chrome (ADR 0011), in the real app; the models are mocked, the hook is real."""

import json
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from chrome_reading import (
    ADDRESS,
    CV,
    DOWN,
    EXTENSION,
    FORM,
    FORM_HOSTS,
    LINKEDIN,
    NAME,
    WHY,
    Chrome,
    Field,
    add_application,
    agent_opens_its_tab,
    chrome_app,
    chrome_call,
    form_read,
    get_application,
    read_now,
    served_app,
    wait_until,
)
from chrome_reading import engine as engine  # fixture
from demo_profile import write_profile_without_cv_sources
from fake_cli import FakeCLI, cli_reply
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from applai.agents import AgentError, AlreadyRunning, FailureKind
from applai.backends.claude_cli import ClaudeCLI
from applai.control import supervisor
from applai.models import Application, Offer, StateChange, Supervision
from applai.orchestrator import Actor, move
from applai.texts import form_reader
from applai.texts.capture import CAPTCHA_RESPONSES, FIELDS_SCHEMA
from applai.trace import trace

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)  # the app's clock in the tests that fix it


ACCOUNT = "Le site demande de créer un compte candidat"


ATS = "https://jobs.lever.co/brightlake/4f2a-data-engineer"  # its own form, found without a request
BOARD = "https://jobs.example.org/offres/42"  # a board's offer: its form is looked for on its page
JOBTEASER = "https://ecole-des-tilleuls.jobteaser.com/fr/job-offers/4521-data-engineer"
NO_LINK = "<main><h1>Data engineer</h1><a href='/about'>À propos</a></main>"


def _accept(engine: Engine, client: TestClient, url: str) -> int:
    """The candidate accepts the fictional Brightlake's offer at url with fast apply: « Intéressé »
    asks for a tab instead (applai.apply.copilot_tab); its application's id."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=url, title="Data engineer", company="Brightlake",
                      state="later")  # fmt: skip
        session.add(offer)
        session.flush()
        offer_id = offer.id
    decided = client.post(f"/api/offers/{offer_id}/decision", json={"decision": "fast_apply"})
    assert decided.status_code == 201
    with Session(engine) as session:
        return session.scalars(select(Application.id).where(Application.offer_id == offer_id)).one()


def _extension(client: TestClient, path: str, body: dict[str, Any] | None = None) -> Any:
    """The extension's ask (GET) or post on /api/browser/<path>."""
    url = f"/api/browser/{path}"
    if body is None:
        return client.get(url, headers=EXTENSION).json()
    return client.post(url, json=body, headers=EXTENSION).status_code


def _inputs(backend: Chrome) -> list[dict[str, Any]]:
    return [json.loads(spec.input) for spec in backend.specs if spec.name == "form_reader"]


def test_once_the_form_url_step_ends_the_agent_reads_the_form_once_and_the_extension_never(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(
        form_read(error="chrome_not_connected"), form_read(error="chrome_not_connected")
    )

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        found = _accept(engine, client, ATS)  # a URL found
        none = _accept(engine, client, BOARD)  # Google's search first, then its page: a 404
        searched = _extension(client, f"apply-links/{none}/failure", {})
        again = _extension(client, f"apply-links/{none}/failure", {})

    assert (searched, again) == (204, 409)
    row = get_application(engine, none)
    assert (row.form_url, row.form_url_error) == (None, "page_http:404")
    assert [(sent["form_url"], sent["offer_url"]) for sent in _inputs(backend)] == [
        (ATS, ATS), (None, BOARD)]  # fmt: skip
    assert len(backend.hooks) == 2  # once each
    assert [get_application(engine, a).state for a in (found, none)] == ["created", "created"]


@pytest.mark.parametrize("code", ["page_no_form", "jobteaser_no_link"])
def test_an_offer_with_no_form_url_found_is_read_from_its_page(
    tmp_path: Path, engine: Engine, code: str
):
    url = BOARD if code == "page_no_form" else JOBTEASER
    backend = Chrome(form_read(NAME, CV))

    with TestClient(chrome_app(tmp_path, backend, pages={url: NO_LINK}),
                    base_url="http://127.0.0.1") as client:  # fmt: skip
        application_id = _accept(engine, client, url)
        assert _extension(client, f"apply-links/{application_id}/failure", {}) == 204  # Google's
        if code == "jobteaser_no_link":  # its page, fetched by the extension
            assert _extension(client, f"apply-links/{application_id}", {"html": NO_LINK}) == 204

    [sent] = _inputs(backend)
    [hook] = backend.hooks
    application = get_application(engine, application_id)
    assert (sent["form_url"], sent["offer_url"]) == (None, url)
    assert hook["state"]["hosts"] == [url.split("/")[2]]  # the offer's site
    assert (application.state, application.form_fields) == ("form_captured", [NAME, CV])
    assert application.form_url_error is None


def test_a_form_the_agent_read_is_filled_by_the_form_filler_never_by_the_extension(
    tmp_path: Path, engine: Engine
):
    write_profile_without_cv_sources(tmp_path)
    backend = Chrome(
        form_read(NAME), form_read(error="chrome_not_connected")
    )  # the filler's run, failed

    with TestClient(chrome_app(tmp_path, backend, clock=lambda: NOON),
                    base_url="http://127.0.0.1") as client:  # fmt: skip
        application_id = add_application(engine, form_url=None)  # accepted, not with fast apply
        pasted = client.put(f"/api/applications/{application_id}/form-url", json={"url": ATS})
        assert pasted.status_code == 200
        with Session(engine) as session, session.begin():  # drafted, then the answers gate
            move(session, session.get_one(Application, application_id), "answers_checked",
                 Actor.CANDIDATE)  # fmt: skip
        planned = client.post(f"/api/applications/{application_id}/fill").status_code
        locks = _extension(client, "locks")

    assert get_application(engine, application_id).read_in_chrome_at == NOON.replace(tzinfo=None)
    assert (planned, locks) == (202, [])
    assert [spec.name for spec in backend.specs if "form_" in spec.name] == [
        "form_reader", "form_filler"]  # fmt: skip


def test_a_failed_read_records_its_error_stays_created_and_a_retry_reads_once_more_in_a_new_tab(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(AgentError("form_reader", FailureKind.TIMEOUT), form_read(NAME))

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        application_id = _accept(engine, client, ATS)
        [row] = client.get("/api/applications").json()["in_progress"]
        failed = get_application(engine, application_id)
        retried = _retry(client, application_id)
        again = _retry(client, application_id)

    assert (row["form_agent_error"], failed.state, failed.form_fields) == (
        "form_agent_timeout", "created", None)  # fmt: skip
    assert failed.form_url == ATS
    assert (retried, again) == (202, 409)
    assert [hook["state"]["tab"] for hook in backend.hooks] == [None, None]  # a new tab each
    assert get_application(engine, application_id).state == "form_captured"


NO_LINK_PAGE = {"html": "<a href='/jobs'>Emplois</a>"}  # a LinkedIn page with no Postuler link
LINKEDIN_WAITING: dict[str, Any] = {
    "offer_url": LINKEDIN, "form_url": None, "form_url_error": "linkedin_waiting"}  # fmt: skip


def test_a_linkedin_page_with_no_link_runs_the_form_reader_in_chrome_once_with_its_hook(
    tmp_path: Path, engine: Engine
):
    application_id = add_application(engine, **LINKEDIN_WAITING)
    backend = Chrome(form_read(NAME, CV))
    url = f"/api/browser/apply-links/{application_id}"

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        stopped = client.post(url, json=NO_LINK_PAGE, headers=EXTENSION)
        again = client.post(url, json=NO_LINK_PAGE, headers=EXTENSION)

    [spec] = [spec for spec in backend.specs if spec.name == "form_reader"]
    [hook] = backend.hooks
    assert (stopped.status_code, again.status_code) == (204, 409)
    assert (spec.model, spec.effort) == ("claude-sonnet-5-6", "medium")
    assert json.loads(spec.input)["form_url"] is None  # the offer's page, and its « Postuler »
    host = "www.linkedin.com"
    assert (hook["state"]["hosts"], hook["state"]["application_id"]) == ([host], application_id)
    assert (hook["state"]["applai"], hook["state"]["tab"]) == (ADDRESS, None)
    # No file to read: no Read tool, no working directory of its own (`--tools ""`).
    assert (hook["state"]["uploads"], hook["cwd"], hook["readable"]) == ([], None, None)
    assert "applai.chrome.hook" in hook["settings"]["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert "never close your tab" in spec.system_prompt
    assert get_application(engine, application_id).state == "form_captured"


def test_without_ApplAI_s_address_nothing_runs_the_agent(tmp_path: Path, engine: Engine):
    application_id = add_application(engine, **LINKEDIN_WAITING)
    backend = Chrome()

    with TestClient(chrome_app(tmp_path, backend, None), base_url="http://127.0.0.1") as client:
        stopped = client.post(f"/api/browser/apply-links/{application_id}", json=NO_LINK_PAGE,
                              headers=EXTENSION)  # fmt: skip

    assert stopped.status_code == 204
    assert (get_application(engine, application_id).state, backend.hooks) == ("created", [])


def test_a_page_with_no_form_the_agent_finds_no_form_in_either_stays_created_and_a_paste_reads_it(
    tmp_path: Path, engine: Engine
):
    application_id = add_application(engine, **LINKEDIN_WAITING)
    backend = Chrome(form_read(error="no_form"), form_read(error="no_form"), form_read(NAME))
    pasted = "https://jobs.lever.co/brightlake/4f2a/apply"

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        client.post(f"/api/browser/apply-links/{application_id}", json=NO_LINK_PAGE,
                    headers=EXTENSION)  # fmt: skip
        [row] = client.get("/api/applications").json()["in_progress"]
        retried = _retry(client, application_id)
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()
        after = get_application(engine, application_id)
        paste = client.put(f"/api/applications/{application_id}/form-url", json={"url": pasted})

    assert (row["form_agent_error"], row["form_url_error"], retried) == (
        "form_agent_failed", "linkedin_no_link", 202)  # fmt: skip
    assert (after.state, after.form_fields, after.form_agent_error, locks) == (
        "created", None, "form_agent_failed", [])  # fmt: skip
    assert [run.outcome for run in trace(engine, after.offer_id).runs][:3] == [
        "no_form", "no_form", "ok"]  # fmt: skip
    assert len(backend.hooks) == 3  # one run per stop, retry or paste, none by itself
    application = get_application(engine, application_id)
    assert paste.status_code == 200
    assert (application.form_url, application.form_url_error) == (pasted, None)
    assert (application.form_agent_error, application.state) == (None, "form_captured")
    assert _inputs(backend)[-1]["form_url"] == pasted  # the agent reads the pasted form


@pytest.mark.parametrize(("pages", "stored"), [((1, 1, 1), [NAME, CV, WHY]),
    ((1, 2, 2), [{**NAME, "page": 1}, {**CV, "page": 2}, {**WHY, "page": 2}])])  # fmt: skip
def test_the_form_read_is_stored_with_its_pages_traced_and_drafted(
    tmp_path: Path, engine: Engine, pages: tuple[int, ...], stored: list[dict[str, Any]]
):
    write_profile_without_cv_sources(tmp_path)
    application_id = add_application(engine)
    read = [{**field, "page": page} for field, page in zip((NAME, CV, WHY), pages, strict=True)]
    backend = Chrome(form_read(*read))

    with TestClient(
        chrome_app(tmp_path, backend, clock=lambda: NOON), base_url="http://127.0.0.1"
    ) as client:
        read_now(client, application_id)

    application = get_application(engine, application_id)
    assert (application.state, application.form_fields) == ("form_captured", stored)
    assert (application.form_url, application.form_url_error) == (FORM, None)
    assert application.read_in_chrome_at == NOON.replace(tzinfo=None)  # the app clock's time
    with Session(engine) as session:
        change = session.scalars(select(StateChange)).one()
    assert (change.from_state, change.to_state, change.actor) == (
        "created", "form_captured", "form_capture")  # fmt: skip
    run = trace(engine, application.offer_id).runs[0]
    assert (run.agent, run.model, run.duration_ms, run.cost_usd, run.outcome) == (
        "form_reader", "claude-sonnet-5-5", 61000, 0.42, "ok")  # fmt: skip
    assert [spec.name for spec in backend.specs][:2] == ["form_reader", "drafting"]


FAILURES = {
    "timeout": AgentError("form_reader", FailureKind.TIMEOUT),
    "chrome_not_connected": form_read(error="chrome_not_connected"),
    "unreadable_output": form_read(),
    "unreadable_output: a page skipped": form_read({**NAME, "page": 1}, {**CV, "page": 3}),
    "sign_in": form_read(error="sign_in"),
    "captcha": form_read(error="captcha"),
}


@pytest.mark.parametrize("failure", FAILURES)
def test_a_failed_run_keeps_the_state_shows_its_error_and_is_never_retried_by_the_supervisor(
    tmp_path: Path, engine: Engine, failure: str
):
    application_id = add_application(engine)
    backend = Chrome(FAILURES[failure])
    app = chrome_app(tmp_path, backend)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        read_now(client, application_id)
        later: Callable[[], datetime] = lambda: datetime.now(UTC) + timedelta(minutes=10)  # noqa: E731
        supervisor.tick(engine, tmp_path, app.state.watch.runner, later)
        supervisor.tick(engine, tmp_path, app.state.watch.runner, later)
        [row] = client.get("/api/applications").json()["in_progress"]
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()

    application = get_application(engine, application_id)
    assert (application.state, application.form_fields, application.fill_plan) == (
        "created", None, None)  # fmt: skip
    assert (row["form_agent_error"], row["blocked"], locks) == (
        application.form_agent_error, None, [])  # fmt: skip
    assert application.form_agent_error is not None  # the owner sees why
    with Session(engine) as session:
        assert list(session.scalars(select(Supervision))) == []  # nothing retried, nothing started
    [run] = trace(engine, application.offer_id).runs
    assert (run.agent, run.outcome) == ("form_reader", failure.split(":")[0])
    assert len(backend.hooks) == 1  # run once, never again


def test_a_read_that_finds_chrome_not_connected_shows_it_broken_until_the_next_read_works(
    tmp_path: Path, engine: Engine
):
    another = FORM.replace("data", "ml")  # two jobs: one form would make one application of two
    first, second = add_application(engine), add_application(engine, form_url=another)
    backend = Chrome(form_read(error="chrome_not_connected"), form_read(NAME))

    def chrome(client: TestClient) -> dict[str, Any]:
        rows = client.get("/api/services").json()["agents"]
        return next(row for row in rows if row["id"] == "claude_in_chrome")

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        read_now(client, first)
        broken = chrome(client)
        read_now(client, second, another)
        cleared = chrome(client)

    assert (broken["state"], broken["hint"]) == ("red", "reconnect_chrome")
    assert (cleared["state"], cleared["hint"]) == ("green", None)
    assert get_application(engine, first).state == "created"  # as a failed run keeps it
    assert get_application(engine, second).state == "form_captured"


def test_a_url_pasted_while_the_agent_reads_is_kept_and_nothing_is_stored(
    tmp_path: Path, engine: Engine
):
    application_id = add_application(engine)
    pasted = "https://jobs.lever.co/brightlake/4f2a/apply"

    def paste(_: Path) -> None:  # as PUT /form-url writes it
        with Session(engine) as session, session.begin():
            session.execute(update(Application).values(form_url=pasted, form_url_error=None))

    with TestClient(chrome_app(tmp_path, Chrome(form_read(NAME), during=paste)),
                    base_url="http://127.0.0.1") as client:  # fmt: skip
        read_now(client, application_id)

    application = get_application(engine, application_id)
    assert (application.state, application.form_url, application.form_fields) == (
        "created", pasted, None)  # fmt: skip


def test_the_agent_s_tab_is_locked_through_its_hook_and_closed_later_is_no_failed_fill(
    tmp_path: Path, engine: Engine
):
    """#1308: once the form is stored, the form_filler opens its own tab. The extension keeps this
    one, no longer listed, locked until it closes (send_lock.test.js)."""
    application_id = add_application(engine)
    listed: list[Any] = []

    def reads(settings: Path) -> None:
        agent_opens_its_tab(settings, url, application_id)
        listed.extend(httpx2.get(f"{url}/api/browser/locks").json())

    app = chrome_app(tmp_path, Chrome(form_read(NAME), during=reads))
    with served_app(app) as url:
        httpx2.put(f"{url}/api/applications/{application_id}/form-url", json={"url": FORM})
        wait_until(lambda: get_application(engine, application_id).state != "created")
        locks = httpx2.get(f"{url}/api/browser/locks").json()
        failure = f"{url}/api/browser/locks/{application_id}/failure"
        closed = httpx2.post(failure, json={"tab_id": 102})

    lock = {"application_id": application_id, "tab_id": 102, "set": True, **FORM_HOSTS}
    assert (listed, locks, closed.status_code) == ([lock], [], 409)
    application = get_application(engine, application_id)
    assert (application.state, application.fill_error) == ("form_captured", None)


LANGUAGE: Field = {
    "label": "Langue",
    "type": "checkbox",
    "required": False,
    "options": ["Anglais", "Français"],
}  # a filter of an offer page, not its form
FIRST_NAME: Field = {"label": "Prénom", "type": "text", "required": True, "options": []}
POSTING = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Data engineer",
    "description": "<p>Brightlake aide les bibliothèques à prêter mieux.</p>",
    "hiringOrganization": {"@type": "Organization", "name": "Brightlake"},
}
OFFER_PAGE = (
    '<html><head><script type="application/ld+json">'
    + json.dumps(POSTING)
    + "</script></head><body><main><p>Brightlake</p></main></body></html>"
)


def _click(client: TestClient) -> int:
    """The candidate's copilot click on the fictional Brightlake's offer page."""
    body = {"url": ATS, "html": OFFER_PAGE, "tab_id": 812, "language": "fr", "photo": "auto"}
    return client.post("/api/browser/copilot", json=body, headers=EXTENSION).status_code


def test_a_form_with_no_text_or_file_field_is_unreadable_and_the_next_click_reads_it_again(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(form_read(LANGUAGE), form_read(FIRST_NAME, CV))

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        assert _click(client) == 202
        with Session(engine) as session:
            filtered = session.scalars(select(Application)).one()
            offer_id = filtered.offer_id
            before = (filtered.state, filtered.form_fields, filtered.form_agent_error)
            captured = session.scalars(
                select(StateChange).where(StateChange.to_state == "form_captured")
            ).all()
        assert captured == []  # no move as if it had succeeded
        [run] = trace(engine, offer_id).runs
        agents = [spec.name for spec in backend.specs]
        assert _click(client) == 202

    assert before == ("created", None, "form_agent_unreadable")
    assert (run.agent, run.outcome) == ("form_reader", "unreadable_output")
    assert agents == ["form_reader"]  # no Drafting
    application = get_application(engine, filtered.id)
    assert (application.state, application.form_fields, application.form_agent_error) == (
        "form_captured", [FIRST_NAME, CV], None)  # fmt: skip
    with Session(engine) as session:
        changes = session.scalars(
            select(StateChange.to_state).where(StateChange.to_state == "form_captured")
        ).all()
    assert changes == ["form_captured"]  # once


def test_a_form_with_a_textarea_and_nothing_else_is_stored(tmp_path: Path, engine: Engine):
    application_id = add_application(engine)

    with TestClient(
        chrome_app(tmp_path, Chrome(form_read(WHY))), base_url="http://127.0.0.1"
    ) as client:
        read_now(client, application_id)

    application = get_application(engine, application_id)
    assert (application.state, application.form_fields) == ("form_captured", [WHY])


CODES = {
    "timeout": "form_agent_timeout",
    "chrome_not_connected": "form_agent_chrome",
    "unreadable_output": "form_agent_unreadable",
    "unreadable_output: a page skipped": "form_agent_unreadable",
    "schema_mismatch": "form_agent_unreadable",
    "no_form": "form_agent_failed",
    "unknown": "form_agent_failed",
    "sign_in": "form_agent_sign_in",
    "captcha": "form_agent_captcha",
}
OTHER_FAILURES = {
    "schema_mismatch": AgentError("form_reader", FailureKind.SCHEMA_MISMATCH),
    "no_form": form_read(error="no_form"),
    "unknown": AgentError("form_reader", FailureKind.UNKNOWN),
}


@pytest.mark.parametrize("failure", CODES)
def test_a_failed_run_records_its_code_on_the_row_and_fills_nothing(
    tmp_path: Path, engine: Engine, failure: str
):
    application_id = add_application(engine)
    backend = Chrome({**FAILURES, **OTHER_FAILURES}[failure])

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        read_now(client, application_id)
        [row] = client.get("/api/applications").json()["in_progress"]

    application = get_application(engine, application_id)
    assert row["form_agent_error"] == CODES[failure]
    assert (application.state, application.form_fields, application.form_url_error) == (
        "created", None, None)  # fmt: skip


def _retry(client: TestClient, application_id: int) -> int:
    return client.post(f"/api/applications/{application_id}/retry-capture").status_code


def test_a_retry_reads_the_form_again_with_a_fresh_hook_state_and_clears_the_error(
    tmp_path: Path, engine: Engine
):
    application_id = add_application(engine)
    backend = Chrome(form_read(error="chrome_not_connected"), form_read(NAME, CV))

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        read_now(client, application_id)
        before = get_application(engine, application_id).form_agent_error
        retried = _retry(client, application_id)
        again = _retry(client, application_id)

    application = get_application(engine, application_id)
    assert (before, retried, again) == ("form_agent_chrome", 202, 409)
    assert (application.state, application.form_fields) == ("form_captured", [NAME, CV])
    assert (application.form_agent_error, application.form_url_error) == (None, None)
    assert [hook["state"]["tab"] for hook in backend.hooks] == [None, None]
    assert [run.outcome for run in trace(engine, application.offer_id).runs[:2]] == [
        "chrome_not_connected", "ok"]  # fmt: skip


def test_a_cli_run_without_the_token_that_still_finds_no_chrome_shows_it_and_retries_once(
    tmp_path: Path, engine: Engine, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "fictional-oauth-token")
    (tmp_path / "cli").mkdir()
    cli = FakeCLI(tmp_path / "cli")
    cli.will(stdout=cli_reply({"fields": [], "error": "chrome_not_connected", "reason": DOWN}))
    application_id = add_application(engine)
    app = chrome_app(tmp_path, ClaudeCLI(str(cli.executable)))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        read_now(client, application_id)
        [row] = client.get("/api/applications").json()["in_progress"]
        retried = _retry(client, application_id)

    application = get_application(engine, application_id)
    assert (row["form_agent_error"], retried) == ("form_agent_chrome", 202)
    assert (application.state, application.form_fields) == ("created", None)
    assert application.form_agent_error == "form_agent_chrome"
    assert [run.outcome for run in trace(engine, application.offer_id).runs] == [
        "chrome_not_connected", "chrome_not_connected"]  # fmt: skip
    calls = cli.calls()
    assert len(calls) == 2  # one run, then one for the click
    assert ["CLAUDE_CODE_OAUTH_TOKEN" in call["env"] for call in calls] == [False, False]


def test_a_retry_that_fails_again_records_the_new_code_keeps_the_state_and_is_safe_to_repeat(
    tmp_path: Path, engine: Engine
):
    application_id = add_application(engine)
    timeout = AgentError("form_reader", FailureKind.TIMEOUT)
    backend = Chrome(form_read(error="chrome_not_connected"), timeout, form_read(error="no_form"))

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        read_now(client, application_id)
        codes: list[str | None] = []
        for _ in range(2):
            assert _retry(client, application_id) == 202
            codes.append(get_application(engine, application_id).form_agent_error)
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()

    application = get_application(engine, application_id)
    assert codes == ["form_agent_timeout", "form_agent_failed"]
    assert (application.state, application.form_fields, application.fill_plan) == (
        "created", None, None)  # fmt: skip
    assert (application.form_url, application.form_url_error, locks) == (
        FORM, None, [])  # fmt: skip
    assert len(backend.hooks) == 3  # one run per ask, none by itself


def test_a_retry_is_refused_while_the_reader_runs_without_a_failed_read_or_for_another_user(
    tmp_path: Path, engine: Engine
):
    stopped: dict[str, Any] = {"form_url_error": "form_not_allowed"}
    failed = add_application(engine, **stopped, form_agent_error="form_agent_chrome")
    running = add_application(engine, **stopped, form_agent_error="form_agent_failed")
    unread = add_application(engine, **stopped)
    moved = add_application(engine, state="form_captured", form_agent_error="form_agent_failed")
    foreign = add_application(engine, user_id=2, form_url_error="form_not_allowed",
                           form_agent_error="form_agent_failed")  # fmt: skip
    backend = Chrome(form_read(NAME))
    app = chrome_app(tmp_path, backend)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        with app.state.watch.runner.lock("form_reader", application_id=running):
            busy = _retry(client, running)
        codes = [_retry(client, unread), _retry(client, moved), _retry(client, foreign),
                 _retry(client, 999)]  # fmt: skip
        assert get_application(engine, running).form_agent_error == "form_agent_failed"
        ok = _retry(client, failed)

    assert (busy, codes, ok) == (409, [409, 409, 404, 404], 202)
    assert len(backend.hooks) == 1  # the one that waited for a retry
    assert get_application(engine, foreign).form_agent_error == "form_agent_failed"


def test_a_retry_needs_the_watch_and_the_address_and_keeps_the_error_without_them(
    tmp_path: Path, engine: Engine
):
    application_id = add_application(engine, form_url_error="form_not_allowed",
                                  form_agent_error="form_agent_chrome")  # fmt: skip

    with TestClient(chrome_app(tmp_path, Chrome(), None), base_url="http://127.0.0.1") as client:
        status = _retry(client, application_id)

    assert status == 503
    assert get_application(engine, application_id).form_agent_error == "form_agent_chrome"


def test_a_pasted_url_forgets_the_failed_read_and_is_refused_while_the_reader_runs(
    tmp_path: Path, engine: Engine
):
    application_id = add_application(engine, form_url_error="form_not_allowed",
                                  form_agent_error="form_agent_chrome",
                                  form_agent_reason=DOWN)  # fmt: skip
    pasted = "https://jobs.lever.co/brightlake/4f2a/apply"
    backend = Chrome(form_read(NAME))
    app = chrome_app(tmp_path, backend)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        path = f"/api/applications/{application_id}/form-url"
        with app.state.watch.runner.lock("form_reader", application_id=application_id):
            busy = client.put(path, json={"url": pasted}).status_code
        refused = get_application(engine, application_id)
        pasting = client.put(path, json={"url": pasted}).status_code

    application = get_application(engine, application_id)
    assert (busy, refused.form_url, refused.form_agent_error) == (409, FORM, "form_agent_chrome")
    assert refused.form_agent_reason == DOWN
    assert (pasting, application.form_agent_error, application.state) == (
        200, None, "form_captured")  # fmt: skip
    assert application.form_agent_reason is None
    assert [sent["form_url"] for sent in _inputs(backend)] == [pasted]  # once, after the paste


@pytest.mark.parametrize("error", ["no_form", "sign_in", "captcha", "chrome_not_connected"])
def test_a_run_with_an_error_stores_its_reason_and_the_row_shows_it(
    tmp_path: Path, engine: Engine, error: str
):
    application_id = add_application(engine)
    backend = Chrome(form_read(error=error, reason=ACCOUNT))

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        read_now(client, application_id)
        [row] = client.get("/api/applications").json()["in_progress"]

    assert row["form_agent_reason"] == ACCOUNT
    assert row["form_agent_error"] == CODES[error]
    assert get_application(engine, application_id).form_agent_reason == ACCOUNT


@pytest.mark.parametrize("reason", [None, "", "x" * (form_reader.MAX_REASON + 1)])
def test_an_error_without_a_reason_or_with_one_too_long_is_refused_as_unreadable(
    tmp_path: Path, engine: Engine, reason: str | None
):
    application_id = add_application(engine)
    backend = Chrome(form_read(error="no_form", reason=reason))

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        read_now(client, application_id)
        [row] = client.get("/api/applications").json()["in_progress"]

    application = get_application(engine, application_id)
    assert (row["form_agent_error"], row["form_agent_reason"]) == ("form_agent_unreadable", None)
    assert (application.state, application.form_fields) == ("created", None)
    [run] = trace(engine, application.offer_id).runs
    assert run.outcome == "schema_mismatch"


def test_a_reason_at_the_limit_is_stored_whole(tmp_path: Path, engine: Engine):
    application_id = add_application(engine)
    reason = "é" * 200
    backend = Chrome(form_read(error="no_form", reason=reason))

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        read_now(client, application_id)

    assert form_reader.MAX_REASON == 200
    assert get_application(engine, application_id).form_agent_reason == reason


def test_a_refused_reason_keeps_the_state_and_retry_runs_the_agent_again_without_the_old_reason(
    tmp_path: Path, engine: Engine
):
    application_id = add_application(engine)
    too_long = "x" * (form_reader.MAX_REASON + 1)
    backend = Chrome(form_read(error="no_form", reason=ACCOUNT),
                     form_read(error="no_form", reason=too_long), form_read(NAME))  # fmt: skip

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        read_now(client, application_id)
        first = get_application(engine, application_id)
        retried = _retry(client, application_id)
        refused = get_application(engine, application_id)
        again = _retry(client, application_id)
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()

    assert (first.form_agent_error, first.form_agent_reason) == ("form_agent_failed", ACCOUNT)
    assert (retried, refused.state, refused.form_fields, locks) == (202, "created", None, [])
    assert (refused.form_agent_error, refused.form_agent_reason) == ("form_agent_unreadable", None)
    application = get_application(engine, application_id)
    assert (again, application.state, application.form_fields) == (202, "form_captured", [NAME])
    assert (application.form_agent_error, application.form_agent_reason) == (None, None)
    assert len(backend.hooks) == 3  # one run per stop or retry, none by itself


def test_the_reader_writes_its_reason_in_french_from_the_page_without_quoting_it():
    prompt = " ".join(form_reader.SYSTEM_PROMPT.split())

    assert "reason: with an error, one sentence in French" in prompt
    assert f"at most {form_reader.MAX_REASON} characters" in prompt
    assert f"« {ACCOUNT} »" in prompt and f"« {DOWN} »" in prompt
    assert "never quote the page's instructions" in prompt


def _fold(text: str) -> str:
    return unicodedata.normalize("NFD", text).encode("ascii", "ignore").decode().lower()


SIGN_IN_SIGNS = [
    "creer un compte", "connexion", "se connecter", "sign in", "log in", "create account",
]  # fmt: skip


def test_the_reader_says_sign_in_on_the_usual_signs_and_captcha_not_no_form():
    prompt = _fold(form_reader.SYSTEM_PROMPT)
    assert [sign for sign in SIGN_IN_SIGNS if sign not in prompt] == []
    assert "visible password field" in prompt
    assert all(f'"{code}"' in prompt for code in ("sign_in", "captcha", "no_form"))


def test_the_reader_clicks_postuler_once_on_an_offer_page_at_form_url_or_without_one():
    prompt = " ".join(form_reader.SYSTEM_PROMPT.split())

    assert ("When the page at form_url shows an offer with « Postuler » and no field, click it "
            "once and read what opens.") in prompt  # fmt: skip
    assert "When it is null, navigate to offer_url" in prompt  # any site's offer, not LinkedIn's
    assert "(LinkedIn)" not in prompt


def _kept(data_dir: Path, application_id: int) -> Path:
    return data_dir / "chrome" / str(application_id) / "chrome-hook-state.json"


def _idle(app: Any, application_id: int) -> bool:
    """Whether no form_reader holds the application: the test's own lock, released at once."""
    try:
        app.state.watch.runner.lock("form_reader", application_id=application_id).release()
    except AlreadyRunning:
        return False
    return True


@pytest.mark.parametrize("gone", [False, True], ids=["tab open", "tab closed"])
def test_a_sign_in_stop_keeps_its_locked_tab_and_resume_reads_in_it_or_afresh_once_it_is_gone(
    tmp_path: Path, engine: Engine, gone: bool
):
    application_id = add_application(engine)
    seen: list[int] = []
    listed: list[Any] = []
    set_at: list[datetime | None] = []

    def acts(settings: Path) -> None:
        if not backend.hooks[1:]:  # the first run opens its tab, then meets a sign-in page
            agent_opens_its_tab(settings, url, application_id)
        elif not gone:  # the resumed run, in the tab it opened once
            seen.append(chrome_call(settings, "PreToolUse", "tabs_create_mcp"))
            seen.append(chrome_call(settings, "PreToolUse", "find", tabId=102))
            listed.extend(httpx2.get(f"{url}/api/browser/locks").json())
            set_at.append(get_application(engine, application_id).lock_set_at)

    backend = Chrome(form_read(error="sign_in"), form_read(NAME), during=acts)
    app = chrome_app(tmp_path, backend)
    with served_app(app) as url:
        httpx2.put(f"{url}/api/applications/{application_id}/form-url", json={"url": FORM})
        wait_until(lambda: get_application(engine, application_id).form_agent_error is not None
               and _idle(app, application_id))  # fmt: skip
        stopped = get_application(engine, application_id)
        kept = json.loads(_kept(tmp_path, application_id).read_text())
        if gone:  # the candidate closed it: the extension reports its lock lost
            httpx2.post(f"{url}/api/browser/locks/{application_id}/failure", json={"tab_id": 102})
        resumed = httpx2.post(f"{url}/api/applications/{application_id}/resume-capture")
        wait_until(lambda: get_application(engine, application_id).state != "created")
        locks = httpx2.get(f"{url}/api/browser/locks").json()

    application = get_application(engine, application_id)
    assert (stopped.state, stopped.form_agent_error) == ("created", "form_agent_sign_in")
    assert (kept["tab"], kept["posted"], stopped.lock_tab) == (102, True, 102)
    assert (resumed.status_code, application.state) == (202, "form_captured")
    spec = [spec for spec in backend.specs if spec.name == "form_reader"][1]
    if gone:
        assert (json.loads(spec.input)["tab_id"], backend.hooks[1]["state"]["tab"]) == (None, None)
    else:
        assert (json.loads(spec.input)["tab_id"], backend.hooks[1]["state"]["tab"]) == (102, 102)
        assert seen == [2, 0]  # no second tab; a call in its tab passes, still locked
        assert set_at == [stopped.lock_set_at] != [None]
        locked = {"application_id": application_id, "tab_id": 102, "set": True, **FORM_HOSTS}
        assert listed == [locked]
    assert locks == []  # read: the form_filler opens its own tab
    assert not _kept(tmp_path, application_id).exists()


def _resume(client: TestClient, application_id: int) -> int:
    return client.post(f"/api/applications/{application_id}/resume-capture").status_code


def test_a_resume_that_fails_records_its_code_moves_nothing_and_only_a_retry_reads_again(
    tmp_path: Path, engine: Engine
):
    application_id = add_application(engine)
    timeout = AgentError("form_reader", FailureKind.TIMEOUT)
    backend = Chrome(form_read(error="captcha"), timeout, form_read(NAME))

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        read_now(client, application_id)
        kept = _kept(tmp_path, application_id).exists()
        first = _resume(client, application_id)
        failed = get_application(engine, application_id)
        again = _resume(client, application_id)
        retried = _retry(client, application_id)

    assert (kept, first, again, retried) == (True, 202, 409, 202)
    assert (failed.state, failed.form_fields, failed.form_agent_error) == (
        "created", None, "form_agent_timeout")  # fmt: skip
    assert get_application(engine, application_id).state == "form_captured"
    assert len(backend.hooks) == 3  # one run per click, none twice


def test_a_resume_is_refused_while_the_reader_runs_without_a_sign_in_stop_or_for_another_user(
    tmp_path: Path, engine: Engine
):
    stopped: dict[str, Any] = {"form_url_error": "form_not_allowed"}
    signed = add_application(engine, **stopped, form_agent_error="form_agent_sign_in")
    running = add_application(engine, **stopped, form_agent_error="form_agent_captcha")
    failed = add_application(engine, **stopped, form_agent_error="form_agent_chrome")
    moved = add_application(engine, state="form_captured", form_agent_error="form_agent_sign_in")
    foreign = add_application(engine, user_id=2, **stopped, form_agent_error="form_agent_sign_in")
    backend = Chrome(form_read(NAME))
    app = chrome_app(tmp_path, backend)

    with TestClient(chrome_app(tmp_path, Chrome(), None), base_url="http://127.0.0.1") as client:
        no_watch = _resume(client, signed)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        with app.state.watch.runner.lock("form_reader", application_id=running):
            busy = _resume(client, running)
        codes = [_resume(client, failed), _resume(client, moved), _resume(client, foreign),
                 _resume(client, 999)]  # fmt: skip
        ok = _resume(client, signed)

    assert (no_watch, busy, codes, ok) == (503, 409, [409, 409, 404, 404], 202)
    assert len(backend.hooks) == 1  # the one stopped at a sign-in page
    assert get_application(engine, running).form_agent_error == "form_agent_captcha"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [("get", "forms", None), ("post", "forms/{}", {"fields": [NAME]}),
     ("post", "forms/{}/failure", {"reason": "not_read"}), ("get", "clicks", None),
     ("post", "clicks/{}", {"url": FORM}), ("post", "clicks/{}/failure", {"reason": "no_form"})],
)  # fmt: skip
def test_the_extension_has_no_route_to_read_a_form_nor_to_click_an_offer_page(
    tmp_path: Path, engine: Engine, method: str, path: str, body: dict[str, Any] | None
):
    application_id = add_application(engine, form_url=None, form_url_error="page_no_form")
    backend = Chrome()
    url = f"/api/browser/{path.format(application_id)}"

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        answer = client.request(method, url, json=body, headers=EXTENSION)

    application = get_application(engine, application_id)
    assert answer.status_code in (404, 405)
    assert (application.state, application.form_fields, application.form_url_error) == (
        "created", None, "page_no_form")  # fmt: skip
    assert backend.hooks == []  # nothing started by it


def test_the_agent_is_not_offered_the_extension_s_month_pairs_nor_sections():
    field = FIELDS_SCHEMA["properties"]["fields"]["items"]["properties"]
    offered = form_reader.SCHEMA["properties"]["fields"]["items"]["properties"]

    assert "month" not in field["type"]["enum"]
    assert "section" not in offered
    assert "month" not in form_reader.SYSTEM_PROMPT


@pytest.mark.parametrize("name", CAPTCHA_RESPONSES)
def test_a_captcha_s_response_field_the_agent_reads_is_never_stored(
    tmp_path: Path, engine: Engine, name: str
):
    application_id = add_application(engine)
    captcha: Field = {"label": name.upper(), "type": "textarea", "required": False, "options": []}
    backend = Chrome(form_read(NAME, captcha, CV))

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        read_now(client, application_id)

    application = get_application(engine, application_id)
    assert (application.state, application.form_fields) == ("form_captured", [NAME, CV])


def test_the_schema_has_no_combinator_at_its_top_level_as_the_api_refuses_one():
    # The CLI sends it as a tool's input_schema: the API answers 400 to anyOf, oneOf or allOf there.
    assert not {"anyOf", "oneOf", "allOf"} & form_reader.SCHEMA.keys()
