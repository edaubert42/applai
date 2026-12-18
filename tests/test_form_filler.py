"""Filling in Chrome: a form the form_reader read is filled by the form_filler agent through
Claude in Chrome (ADR 0011), in the real app; the models are mocked, the hook is real."""

import base64
import json
import shlex
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session
from test_form_reader import (  # type: ignore[import-not-found]
    CV,
    EXTENSION,
    EXTENSION_ID,
    FORM,
    FORM_HOSTS,
    LINKEDIN,
    NAME,
    OFFER,
    Chrome,
    _app,  # pyright: ignore[reportPrivateUsage]
    _application,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
)
from test_form_reader import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, Usage
from applai.chrome.settings import STATE
from applai.control import supervisor
from applai.form import form_filler
from applai.models import AgentRun, Application, Offer, StateChange, Supervision
from applai.offers.triage import prompt_facts
from applai.orchestrator import Actor, move
from applai.pipeline.review import review_in_background
from applai.profile import load_profile
from applai.trace import trace

ADDRESS = "http://127.0.0.1:9"  # nothing answers: the hook's post of its tab fails, and is retried
CV_NAME, TAB = "CV_Jeanne_Dupont.pdf", 102
PNG, LAST = b"\x89PNG\r\n\x1a\nfirst", b"\xff\xd8\xfflast"  # Claude in Chrome's may be JPEG
FILLED = [{"field": 0, "value": "Jeanne Dupont", "file": None, "unfilled": None},
          {"field": 1, "value": None, "file": [CV_NAME], "unfilled": None}]  # fmt: skip
REPOSITORY = Path(__file__).parents[1]
LOCALES = REPOSITORY / "frontend" / "src" / "locales"


pytestmark = pytest.mark.usefixtures("profile_with_cv")


def _checked(engine: Engine, offer_url: str = OFFER, read: bool = True, **values: Any) -> int:
    """An application whose answers are checked, its form read in Chrome unless read is False."""
    at = datetime.now(UTC).replace(tzinfo=None) if read else None
    return _application(engine, offer_url, state="answers_checked", form_fields=[NAME, CV],
                        read_in_chrome_at=at, **values)  # fmt: skip


def _filled(error: str | None = None) -> AgentResult:
    usage = Usage(model="claude-sonnet-5-5", duration_ms=95000, cost_usd=0.61)
    output = {"fields": [] if error else FILLED, "error": error, "unread_fields": []}
    return AgentResult(output=output, usage=usage)


def _hook(settings: Path, event: str, tool: str, tool_input: Any = None, response: Any = None):
    """Claude Code running the settings' hook on one Claude in Chrome call, which passes."""
    hooks = json.loads(settings.read_text())["hooks"][event][0]["hooks"]
    call: dict[str, Any] = {"hook_event_name": event, "tool_name": f"mcp__claude-in-chrome__{tool}",
                            "tool_input": tool_input or {}, "tool_response": response}  # fmt: skip
    done = subprocess.run(shlex.split(hooks[0]["command"]), input=json.dumps(call), text=True,
                          capture_output=True)  # fmt: skip
    assert done.returncode == 0, done.stderr


def _path_refused(settings: Path, path: str) -> bool:
    """Whether the settings' hook refuses the agent's upload of the file at path in its tab for
    its path. Nothing answers at ADDRESS: a path it lets through is refused for the tab's lock."""
    hooks = json.loads(settings.read_text())["hooks"]["PreToolUse"][0]["hooks"]
    call = {"hook_event_name": "PreToolUse", "tool_name": "mcp__claude-in-chrome__file_upload",
            "tool_input": {"paths": [path], "ref": "ref_7", "tabId": TAB}}  # fmt: skip
    done = subprocess.run(shlex.split(hooks[0]["command"]), input=json.dumps(call), text=True,
                          capture_output=True)  # fmt: skip
    assert done.returncode == 2, done.stderr
    return "with the paths you were given" in done.stderr


def open_its_tab(settings: Path) -> None:
    """The agent opens its tab, TAB, and the hook records it."""
    listed = [{"tabId": 101, "url": "chrome://newtab/"}]
    _hook(settings, "PreToolUse", "tabs_context_mcp")
    _hook(settings, "PostToolUse", "tabs_context_mcp", response={"availableTabs": listed})
    _hook(settings, "PreToolUse", "tabs_create_mcp")
    listed.append({"tabId": TAB, "url": "about:blank"})
    _hook(settings, "PostToolUse", "tabs_create_mcp", response={"availableTabs": listed})


def take_screenshots(settings: Path, tab: int = TAB) -> None:
    """The agent takes two screenshots in its tab; the hook keeps them."""
    for image, mime in ((PNG, "image/png"), (LAST, "image/jpeg")):
        shot = [{"type": "image", "data": base64.b64encode(image).decode(), "mimeType": mime}]
        _hook(settings, "PostToolUse", "computer", {"action": "screenshot", "tabId": tab}, shot)


def opens_its_tab(engine: Engine, lock: str = "set") -> Callable[[Path], None]:
    """The agent opens its tab, the hook records it, the extension locks it (set), not yet
    (pending) or fails to (failed, as applai.form.browser.lock_failed records it), and the agent
    takes two screenshots there."""

    def during(settings: Path) -> None:
        state = json.loads((settings.parent / STATE).read_text())
        if state.get("copilot"):
            tab = state["tab"]
            _hook(settings, "PostToolUse", "tabs_context_mcp",
                  response={"availableTabs": [{"tabId": tab, "url": FORM}]})  # fmt: skip
        else:
            open_its_tab(settings)
            tab = TAB
        with Session(engine) as session, session.begin():  # as the hook and the extension post it
            now = datetime.now(UTC).replace(tzinfo=None) if lock == "set" else None
            session.execute(update(Application).values(
                lock_tab=None if lock == "failed" else tab, lock_set_at=now,
                fill_error="fill_lock_failed" if lock == "failed" else None))  # fmt: skip
        take_screenshots(settings, tab=tab)

    return during


def filled_in_chrome(
    engine: Engine, data_dir: Path, application_id: int, fields: list[dict[str, Any]],
    *reviews: AgentResult | Exception,
) -> Chrome:  # fmt: skip
    """The form_filler fills the planned application in a tab it opens, as the extension's ask
    starts it, and returns its models; each of reviews answers one Review run after it."""
    with Session(engine) as session, session.begin():
        session.get_one(Application, application_id).read_in_chrome_at = datetime.now(UTC).replace(
            tzinfo=None)  # fmt: skip
    usage = Usage(model="claude-sonnet-5-5", duration_ms=1, cost_usd=0.01)
    complete = [{"value": None, "file": None, "unfilled": None, **f} for f in fields]
    output = {"fields": complete, "error": None, "unread_fields": []}
    filled = AgentResult(output=output, usage=usage)
    backend = Chrome(filled, *reviews, during=opens_its_tab(engine))
    runner = AgentRunner(backend)
    form_filler.fill_in_chrome(engine, data_dir, runner, application_id, ADDRESS,
                               runner.lock(form_filler.AGENT, application_id=application_id),
                               lambda: datetime.now(UTC), review_in_background)  # fmt: skip
    return backend


def _client(tmp_path: Path, backend: Chrome, address: str | None = ADDRESS) -> TestClient:
    return TestClient(_app(tmp_path, backend, address), base_url="http://127.0.0.1")


def _fills(client: TestClient) -> list[dict[str, Any]]:
    """The extension's ask for the tabs to lock, each minute and before each send: it starts
    the form_filler."""
    return client.get("/api/browser/locks", headers=EXTENSION).json()


def _plan(client: TestClient, application_id: int) -> int:
    """« Réessayer »: plan the fill again, as after a failure."""
    return client.post(f"/api/applications/{application_id}/fill").status_code


@pytest.mark.parametrize(("form_url", "offer_url", "host"), [
    (FORM, OFFER, "careers.brightlake.example"), (None, LINKEDIN, "www.linkedin.com"),
    (None, OFFER, "jobs.example.org")])  # a form « Postuler » opened in the page  # fmt: skip
def test_a_planned_form_read_in_chrome_is_filled_by_the_agent_in_a_new_tab_with_its_files(
    tmp_path: Path, engine: Engine, form_url: str | None, offer_url: str, host: str
):
    application_id = _checked(engine, offer_url, form_url=form_url)
    refused: list[bool] = []

    def during(settings: Path) -> None:  # the agent tries its copy, then any other file
        open_its_tab(settings)
        copy = json.loads((settings.parent / STATE).read_text())["uploads"][0]
        others = (tmp_path / "cv.pdf", settings.parent / STATE, Path(copy).parent.parent / "x")
        refused.extend(_path_refused(settings, str(path)) for path in (copy, *others))

    backend = Chrome(_filled(), during=during)

    with _client(tmp_path, backend) as client:
        planned = _plan(client, application_id)
        served = _fills(client)

    [spec] = [spec for spec in backend.specs if spec.name == "form_filler"]
    [hook] = backend.hooks
    sent, uploaded, cwd = json.loads(spec.input), hook["state"]["uploads"], hook["cwd"]
    assert (planned, served) == (202, [])  # never served to the extension
    assert (spec.model, spec.effort, sent["form_url"]) == ("claude-sonnet-5-5", "medium", form_url)
    assert sent["offer_url"].startswith(offer_url)
    assert sent.keys() == {"form_url", "offer_url", "actions", "fields", "cv"}  # no choice
    assert sent["cv"] == uploaded[0]  # the same copy, for a CV field on a page not read
    assert sent["actions"] == [
        {"field": 0, "label": "Nom complet", "kind": "fill", "value": "Jeanne Dupont"},
        {"field": 1, "label": "CV", "kind": "attach", "value": uploaded[0]}]  # fmt: skip
    assert Path(uploaded[0]).name == CV_NAME  # a copy in the run's directory, the hook allows
    # The CLI works in a directory of the run that holds that copy alone, under uploads/: its
    # Read tool reaches no hook state, settings or screenshot, nothing of the repository or of
    # the data directory.
    assert Path(uploaded[0]).parent == cwd / "uploads" and cwd.is_absolute()
    assert hook["readable"] == [f"uploads/{CV_NAME}"]
    for root in (REPOSITORY, tmp_path):
        assert not cwd.is_relative_to(root) and not root.is_relative_to(cwd)
    assert refused == [False, True, True, True]  # the hook refuses any other path
    assert (hook["state"]["hosts"], hook["state"]["tab"]) == ([host], None)  # a new tab
    assert "never click a send button" in spec.system_prompt.lower()


def test_an_application_read_by_the_extension_is_filled_by_the_agent(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine, read=False)  # read before the agents read every form
    backend = Chrome(_filled(), during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()

    application = _get(engine, application_id)
    assert (application.state, application.filled_fields) == ("filled", FILLED)
    assert _runs(engine, application_id)[0] == "form_filler"
    assert locks == [{"application_id": application_id, "tab_id": TAB, "set": True, **FORM_HOSTS}]


OTHER_TAB = 7  # the tab another application's agent filled, locked
_LOCK = {"tab_id": OTHER_TAB, "set": True, **FORM_HOSTS}


def _locked_elsewhere(engine: Engine) -> int:
    """A filled application whose tab the extension locked."""
    return _application(engine, state="filled", lock_tab=OTHER_TAB, lock_set_at=_NOW)


def _locks_of(engine: Engine) -> list[tuple[int | None, datetime | None]]:
    with Session(engine) as session:
        return [(a.lock_tab, a.lock_set_at) for a in session.scalars(
            select(Application).order_by(Application.id))]  # fmt: skip


def test_the_ask_for_the_locks_starts_the_agent_and_answers_as_before_it(
    tmp_path: Path, engine: Engine
):
    other = _locked_elsewhere(engine)
    application_id = _checked(engine)

    def during(settings: Path) -> None:  # its tab opened, then locked by the extension
        open_its_tab(settings)
        with Session(engine) as session, session.begin():
            application = session.get_one(Application, application_id)
            application.lock_tab, application.lock_set_at = TAB, _NOW
        take_screenshots(settings)

    with _client(tmp_path, Chrome(_filled(), during=during)) as client:
        _plan(client, application_id)
        asked = _fills(client)
        then = _fills(client)
        gone = [client.get("/api/browser/fills", headers=EXTENSION).status_code,
                client.post(f"/api/browser/fills/{application_id}/failure", headers=EXTENSION,
                            json={"reason": "not_filled"}).status_code]  # fmt: skip

    assert asked == [{"application_id": other, **_LOCK}]  # what it answered before the agent
    assert _get(engine, application_id).filled_fields == FILLED
    assert _runs(engine, application_id)[0] == "form_filler"
    assert then == [{"application_id": other, **_LOCK},
                    {"application_id": application_id, "tab_id": TAB, "set": True,
                     **FORM_HOSTS}]  # fmt: skip
    assert gone == [404, 404]  # the extension's fill routes are removed


@pytest.mark.parametrize("failure", ["cap unreadable", "lock held"])
def test_a_start_that_fails_leaves_the_locks_and_their_answer_and_the_next_ask_starts_it(
    tmp_path: Path, engine: Engine, failure: str
):
    other = _locked_elsewhere(engine)
    application_id = _checked(engine)
    if failure == "cap unreadable":
        _setting(tmp_path, "filling_agents_max: 0\n")
    app = _app(tmp_path, Chrome(_filled(), during=opens_its_tab(engine)), ADDRESS)
    before = _locks_of(engine)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _plan(client, application_id)
        runner: AgentRunner = app.state.watch.runner
        if failure == "lock held":  # another run holds the agent on it
            with runner.lock("form_filler", application_id=application_id):
                asked = _fills(client)
        else:
            asked = _fills(client)
        failed = (_locks_of(engine), _get(engine, application_id), _runs(engine, application_id))
        if failure == "cap unreadable":  # fixed, then « Réessayer », as the error says
            (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
            _plan(client, application_id)
        _fills(client)

    locks, stayed, runs = failed
    assert asked == [{"application_id": other, **_LOCK}]
    assert (locks, stayed.state, runs) == (before, "answers_checked", [])
    assert stayed.fill_error == ("fill_agent_settings" if failure == "cap unreadable" else None)
    assert _get(engine, application_id).state == "filled"
    assert _runs(engine, application_id)[0] == "form_filler"


def test_the_filler_clicks_postuler_once_on_an_offer_page_at_form_url_or_without_one():
    prompt = " ".join(form_filler.SYSTEM_PROMPT.split())

    assert ("When the page at form_url shows an offer with « Postuler » and no field, click it "
            "once and fill what opens.") in prompt  # fmt: skip
    assert "When it is null, navigate to offer_url" in prompt  # any site's offer, not LinkedIn's
    assert "(LinkedIn)" not in prompt


def test_the_filler_cancels_an_entry_the_site_opened_from_the_cv_or_reports_it_in_error():
    prompt = " ".join(form_filler.SYSTEM_PROMPT.split())

    assert (
        "After each upload, look for an entry the site opened itself, still in edit mode" in prompt
    )
    assert "with a required field in error" in prompt
    assert "cancel it (« Cancel », « Annuler »)" in prompt
    assert "when it stays listed without its required field, delete it" in prompt
    assert "its bin button, then « Yes » (« Oui »)" in prompt
    assert "Leave an entry the site saved as it is" in prompt
    assert "When you cannot cancel or delete it, list its field in error in unread_fields" in prompt
    assert "error, only for such an entry's field: the page's error, as written" in prompt


def test_a_run_that_attaches_no_file_for_a_candidate_without_a_cv_may_read_no_file(
    tmp_path: Path, engine: Engine
):
    write_profile_without_cv_sources(tmp_path)  # and no fixed CV either
    at = datetime.now(UTC).replace(tzinfo=None)
    application_id = _application(engine, state="answers_checked", form_fields=[NAME],
                                  read_in_chrome_at=at)  # fmt: skip
    backend = Chrome(_filled())

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)

    [hook] = backend.hooks
    assert (hook["state"]["uploads"], hook["cwd"], hook["readable"]) == ([], None, None)
    assert json.loads(backend.specs[0].input)["cv"] is None


def test_a_refused_upload_is_kept_on_its_field_the_review_flags_it_and_it_is_filled_again(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    refused = [FILLED[0], {"field": 1, "value": None, "file": None, "unfilled": "refused"}]
    usage = Usage(model="claude-sonnet-5-5", duration_ms=95000, cost_usd=0.61)
    no_problem = AgentResult(output={"problems": []}, usage=usage)
    backend = Chrome(AgentResult(output={"fields": refused, "error": None, "unread_fields": []},
                             usage=usage),
                     no_problem, _filled(), no_problem, during=opens_its_tab(engine))  # fmt: skip

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        stayed = _get(engine, application_id)
        again = client.post(f"/api/applications/{application_id}/fill-again").status_code
        _fills(client)  # « Remplir à nouveau »: the next ask runs the agent once more
        reviewed = client.get(f"/api/applications/{application_id}/review").json()

    assert (stayed.state, stayed.filled_fields) == ("reviewed", refused)
    [cv] = [field for field in review["fields"] if field["label"] == "CV"]
    assert (cv["unfilled"], cv["file"]) == ("refused", [])
    assert review["problems"] == [
        {"severity": "blocking", "field": "CV", "message": "required_empty"}]  # fmt: skip
    assert again == 204
    assert [spec.name for spec in backend.specs] == ["form_filler", "review"] * 2
    assert all(hook["readable"] == [f"uploads/{CV_NAME}"] for hook in backend.hooks)
    application = _get(engine, application_id)
    assert (application.state, application.filled_fields) == ("reviewed", FILLED)
    assert (reviewed["problems"], application.fill_error) == ([], None)


def test_the_fill_is_stored_traced_reviewed_and_its_tab_locked_until_final_validation(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    backend = Chrome(_filled(), during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        shown = client.get(f"/api/applications/{application_id}/screenshot")
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()
        with Session(engine) as session, session.begin():  # as a review with no problem
            application = session.get_one(Application, application_id)
            application.review_problems, application.review_error = [], None
            move(session, application, "reviewed", Actor.REVIEW)
        validate = client.post(f"/api/applications/{application_id}/validate-and-authorize",
                               json={"state": "reviewed"}).status_code  # fmt: skip
        lifted = client.get("/api/browser/locks", headers=EXTENSION).json()
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    application = _get(engine, application_id)
    assert (application.filled_fields, application.fill_again_at) == (FILLED, None)
    assert (shown.content, shown.headers["content-type"]) == (LAST, "image/jpeg")
    with Session(engine) as session:
        change = session.scalars(select(StateChange).order_by(StateChange.id)).first()
        assert change is not None
        moved = (change.from_state, change.to_state, change.actor)
    assert moved == ("answers_checked", "filled", "filling")
    run = trace(engine, application.offer_id).runs[0]
    assert (run.agent, run.model, run.duration_ms, run.cost_usd, run.outcome) == (
        "form_filler", "claude-sonnet-5-5", 95000, 0.61, "ok")  # fmt: skip
    assert [spec.name for spec in backend.specs] == ["form_filler", "review"]
    assert locks == [{"application_id": application_id, "tab_id": TAB, "set": True, **FORM_HOSTS}]
    assert (validate, lifted, sends) == (204, [], [{"application_id": application_id, "url": FORM}])


FAILURES: dict[str, tuple[AgentResult | Exception, str, str | None]] = {
    "timeout": (AgentError("form_filler", FailureKind.TIMEOUT), "fill_agent_timeout", "timeout"),
    "chrome_not_connected": (_filled("chrome_not_connected"), "fill_agent_chrome",
                             "chrome_not_connected"),
    "no_screenshot": (_filled(), "fill_agent_no_screenshot", "no_screenshot"),
    "no_form": (_filled("no_form"), "fill_agent_failed", "no_form"),
    "sign_in_needed": (_filled("sign_in_needed"), "fill_agent_failed", "sign_in_needed"),
    "unknown": (AgentError("form_filler", FailureKind.UNKNOWN), "fill_agent_failed", "unknown"),
    "unreadable": (AgentError("form_filler", FailureKind.UNREADABLE_OUTPUT),
                   "fill_agent_unreadable", "unreadable_output"),
    "not locked": (_filled(), "fill_agent_failed", "not_locked"),
    "lock failed": (_filled(), "fill_lock_failed", "not_locked"),  # the extension's code stays
    "no letter file": (_filled(), "fill_agent_failed", None),  # before any run
}  # fmt: skip


@pytest.mark.parametrize("failure", FAILURES)
def test_a_failed_run_shows_its_code_keeps_the_state_and_is_blocked_never_run_again(
    tmp_path: Path, engine: Engine, failure: str
):
    result, code, outcome = FAILURES[failure]
    letter: dict[str, Any] = {"fill_plan": [{"field": 1, "label": "CV", "kind": "attach",
                                             "value": "cover_letter"}]}  # fmt: skip
    application_id = _checked(engine, **(letter if outcome is None else {}))
    lock = {"not locked": "pending", "lock failed": "failed"}.get(failure)
    backend = Chrome(result, during=None if lock is None else opens_its_tab(engine, lock))
    app = _app(tmp_path, backend, ADDRESS)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        if outcome is not None:
            _plan(client, application_id)
        _fills(client)
        later: Callable[[], datetime] = lambda: datetime.now(UTC) + timedelta(minutes=10)  # noqa: E731
        supervisor.tick(engine, tmp_path, app.state.watch.runner, later)
        supervisor.tick(engine, tmp_path, app.state.watch.runner, later)
        _fills(client)
        [row] = client.get("/api/applications").json()["in_progress"]
        agents = client.get("/api/services").json()["agents"]

    application = _get(engine, application_id)
    assert (application.state, application.filled_fields) == ("answers_checked", None)
    assert (row["fill_error"], row["blocked"]["error"]) == (code, code)
    assert not (tmp_path / "applications" / str(application_id) / "filled.png").exists()
    with Session(engine) as session:
        assert [act.action for act in session.scalars(select(Supervision))] == ["blocked"]
    runs = trace(engine, application.offer_id).runs
    assert [(run.agent, run.outcome) for run in runs] == ([("form_filler", outcome)] if outcome
                                                          else [])  # fmt: skip
    assert len(backend.hooks) == (1 if outcome else 0)  # run once at most, never by itself
    chrome = [agent["state"] for agent in agents if agent["id"] == "claude_in_chrome"]
    assert chrome == (["red"] if failure == "chrome_not_connected" else ["green"] if runs else [])
    for language in ("fr", "en"):  # shown on the row in French, and in English
        assert f"message.{code}" in json.loads((LOCALES / f"{language}.json").read_text())


@pytest.mark.parametrize("read", [True, False])  # in Chrome, or by the extension before
def test_a_retry_plans_again_and_fills_a_fresh_tab_once_and_one_run_at_a_time(
    tmp_path: Path, engine: Engine, read: bool
):
    application_id = _checked(engine, read=read)
    runs = iter([None, opens_its_tab(engine)])  # the first run reaches no browser

    def during(settings: Path) -> None:
        if (run := next(runs)) is not None:
            run(settings)

    backend = Chrome(_filled("chrome_not_connected"), _filled(), during=during)
    with _client(tmp_path, backend, None) as client:  # without applAI's address: no run
        _plan(client, application_id)
        _fills(client)
    app = _app(tmp_path, backend, ADDRESS)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        runner = app.state.watch.runner
        with (runner.lock("form_filler", application_id=application_id + 1),
              runner.lock("form_filler", application_id=application_id + 2)):  # fmt: skip
            _fills(client)  # two other runs hold the agent: this one waits
        waited = len(backend.hooks)
        _fills(client)
        failed = _get(engine, application_id).fill_error
        retried = _plan(client, application_id)
        _fills(client)
        _fills(client)  # the next minute's ask: the form is filled, nothing runs again

    application = _get(engine, application_id)
    assert (waited, failed, retried, application.state) == (0, "fill_agent_chrome", 202, "filled")
    first, second = backend.hooks
    assert (first["state"]["tab"], second["state"]["tab"]) == (None, None)  # each a new tab
    assert first["state"]["uploads"] != second["state"]["uploads"]  # each its own directory
    assert [run.outcome for run in trace(engine, application.offer_id).runs[:2]] == [
        "chrome_not_connected", "ok"]  # fmt: skip


def test_a_screenshot_write_failure_rolls_back_records_the_error_and_retries_cleanly(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    blocker = tmp_path / "applications" / str(application_id) / "filled.png"
    blocker.mkdir(parents=True)  # makes write_bytes raise IsADirectoryError (OSError)
    backend = Chrome(_filled(), _filled(), during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        failed = _get(engine, application_id)
        _fills(client)  # recorded as failed: not run again until « Réessayer »
        ran_before_retry = len(backend.hooks)
        blocker.rmdir()
        retried = _plan(client, application_id)
        _fills(client)

    application = _get(engine, application_id)
    assert (failed.state, failed.filled_fields, failed.fill_error) == (
        "answers_checked", None, "fill_agent_failed")  # fmt: skip
    assert (ran_before_retry, retried, application.state) == (1, 202, "filled")
    assert [run.outcome for run in trace(engine, application.offer_id).runs[:2]] == [
        "unexpected", "ok"]  # fmt: skip


def test_a_form_filled_in_chrome_says_so_on_its_review_while_one_read_by_the_extension_does_not(
    tmp_path: Path, engine: Engine
):
    in_chrome, by_extension = _checked(engine), _checked(engine, read=False)

    with _client(tmp_path, Chrome()) as client:
        flags = [client.get(f"/api/applications/{i}/review").json()["filled_in_chrome"]
                 for i in (in_chrome, by_extension)]  # fmt: skip

    assert flags == [True, False]


def test_a_failure_after_the_run_returned_is_the_run_outcome_too_and_a_retry_is_safe(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    opens = opens_its_tab(engine)
    broken = iter([True, False])

    def during(settings: Path) -> None:
        opens(settings)
        if next(broken):  # the hook state is unreadable once the agent is done
            (settings.parent / STATE).write_text("not json")

    backend = Chrome(_filled(), _filled(), during=during)
    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        failed = _get(engine, application_id)
        _fills(client)  # recorded as failed: not run again until « Réessayer »
        ran_before_retry = len(backend.hooks)
        retried = _plan(client, application_id)
        _fills(client)

    application = _get(engine, application_id)
    assert (failed.state, failed.fill_error) == ("answers_checked", "fill_agent_failed")
    assert (ran_before_retry, retried, application.state) == (1, 202, "filled")
    assert [run.outcome for run in trace(engine, application.offer_id).runs[:2]] == [
        "unexpected", "ok"]  # fmt: skip


_NOW = datetime.now(UTC).replace(tzinfo=None)


def _setting(tmp_path: Path, line: str) -> None:
    with (tmp_path / "settings.yaml").open("a") as settings:
        settings.write(line)


class Asking:
    """While each agent works, the extension asks for fills again, the next minute's ask."""

    def __init__(self) -> None:
        self.client: TestClient | None = None
        self.now = self.most = 0

    def __call__(self, settings: Path) -> None:
        assert self.client is not None
        self.now += 1
        self.most = max(self.most, self.now)
        _fills(self.client)
        self.now -= 1


def _runs(engine: Engine, application_id: int) -> list[str]:
    return [run.agent for run in trace(engine, _get(engine, application_id).offer_id).runs]


@pytest.mark.parametrize(("line", "at_once"), [("", 2), ("filling_agents_max: 3\n", 3)])
def test_at_most_n_agents_fill_at_once_and_the_next_application_waits_its_turn(
    tmp_path: Path, engine: Engine, line: str, at_once: int
):
    _setting(tmp_path, line)
    ids = [_checked(engine) for _ in range(at_once + 1)]
    asking = Asking()
    backend = Chrome(*[_filled()] * (at_once + 1), during=asking)

    with _client(tmp_path, backend) as client:
        asking.client = client
        for application_id in ids:
            _plan(client, application_id)
        _fills(client)
        last_waited = (_runs(engine, ids[-1]), _get(engine, ids[-1]).fill_error)
        _fills(client)  # the agents are done: its turn

    assert asking.most == at_once
    assert [_runs(engine, i) for i in ids[:-1]] == [["form_filler"]] * at_once  # in their order
    assert (last_waited, _runs(engine, ids[-1])) == (([], None), ["form_filler"])


@pytest.mark.parametrize("decision", ["validate", "drop"])
def test_no_agent_starts_while_m_applications_wait_for_final_validation_until_one_leaves(
    tmp_path: Path, engine: Engine, decision: str
):
    waiting = [_application(engine, state=s) for s in
               ("filled", "reviewed", "reviewed", "form_checked", "form_checked")]  # fmt: skip
    application_id = _checked(engine)
    backend = Chrome(_filled())

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        _fills(client)
        held = (len(backend.hooks), _get(engine, application_id).fill_error)
        body = {"reasons": ["salary"]} if decision == "drop" else None
        decided = client.post(f"/api/applications/{waiting[-1]}/{decision}", json=body)
        _fills(client)

    assert held == (0, None)
    assert (decided.status_code, len(backend.hooks)) == (204, 1)


def test_an_agent_at_work_counts_against_the_cap_set_in_the_settings(
    tmp_path: Path, engine: Engine
):
    _setting(tmp_path, "final_validation_max: 2\n")
    _application(engine, state="reviewed")
    first, second = _checked(engine), _checked(engine)
    asking = Asking()
    backend = Chrome(_filled(), during=asking)

    with _client(tmp_path, backend) as client:
        asking.client = client
        _plan(client, first)
        _plan(client, second)
        _fills(client)  # one reviewed, one at work: the cap of 2 is reached

    assert (asking.most, _runs(engine, first), _runs(engine, second)) == (1, ["form_filler"], [])


def test_an_invalid_cap_setting_shows_on_the_application_and_a_retry_once_fixed_fills_it(
    tmp_path: Path, engine: Engine
):
    _setting(tmp_path, "filling_agents_max: 0\n")
    application_id = _checked(engine)
    backend = Chrome(_filled())

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        _fills(client)
        [row] = client.get("/api/applications").json()["in_progress"]
        ran = len(backend.hooks)
        (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
        retried = _plan(client, application_id)
        _fills(client)

    assert (row["state"], row["fill_error"], ran) == ("answers_checked", "fill_agent_settings", 0)
    assert (retried, len(backend.hooks)) == (202, 1)
    for language in ("fr", "en"):
        words = json.loads((LOCALES / f"{language}.json").read_text())
        assert "message.fill_agent_settings" in words


def test_a_failed_write_of_the_settings_error_leaves_no_lock_and_a_retry_fills(
    tmp_path: Path, engine: Engine
):
    _setting(tmp_path, "filling_agents_max: 0\n")
    application_id = _checked(engine)
    backend = Chrome(_filled())
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TRIGGER no_error BEFORE UPDATE OF fill_error ON applications "
            "BEGIN SELECT RAISE(ABORT, 'disk full'); END"
        )

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        with pytest.raises(Exception, match="disk full"):
            _fills(client)
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TRIGGER no_error")
        (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
        _fills(client)

    assert (
        _get(engine, application_id).fill_error != "fill_agent_settings",
        len(backend.hooks),
    ) == (True, 1)


def test_the_board_says_each_application_s_agent_state(tmp_path: Path, engine: Engine):
    running, waiting = _checked(engine), _checked(engine)
    to_validate = _application(engine, state="reviewed", read_in_chrome_at=_NOW)
    by_extension = _checked(engine, read=False)  # read by the extension: filled by the agent too
    validate_too = _application(engine, state="reviewed")
    seen: list[dict[int, str | None]] = []
    client = _client(tmp_path, Chrome(_filled(), during=lambda _: seen.append(states())))

    def states() -> dict[int, str | None]:
        board = client.get("/api/applications").json()
        return {row["id"]: row["agent_state"] for group in board.values() for row in group}

    with client:
        for application_id in (running, waiting, by_extension):
            _plan(client, application_id)
        _fills(client)

    assert seen == [{running: "running", waiting: "waiting", to_validate: "to_validate",
                     by_extension: "waiting", validate_too: "to_validate"}]  # fmt: skip


def test_one_application_never_has_two_agents_and_a_retry_after_a_crash_starts_one(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine, fill_plan=[])
    with Session(engine) as session, session.begin():  # applAI stopped during its run
        session.add(AgentRun(user_id=1, offer_id=_get(engine, application_id).offer_id,
                             application_id=application_id, agent="form_filler", model="m",
                             started_at=_NOW, duration_ms=0,
                             outcome="running"))  # fmt: skip
    asking = Asking()
    backend = Chrome(_filled(), _filled(), during=asking)

    with _client(tmp_path, backend) as client:
        asking.client = client
        crashed = _get(engine, application_id).fill_error
        _fills(client)
        retried = [_plan(client, application_id), _plan(client, application_id)]
        _fills(client)
        _fills(client)

    assert (crashed, retried) == ("interrupted_filling", [202, 202])
    assert (asking.most, len(backend.hooks)) == (1, 1)
    assert _runs(engine, application_id) == ["form_filler", "form_filler"]  # the crashed one


def _waiting_on(client: TestClient) -> dict[int, dict[str, Any] | None]:
    board = client.get("/api/applications").json()
    return {row["id"]: row["waiting_on"] for group in board.values() for row in group}


def test_a_fill_waiting_for_final_validations_says_how_many_wait_and_the_maximum(
    tmp_path: Path, engine: Engine
):
    for state in ("filled", "reviewed", "reviewed", "form_checked", "form_checked"):
        _application(engine, state=state)
    application_id = _checked(engine)

    with _client(tmp_path, Chrome(_filled())) as client:
        _plan(client, application_id)
        _fills(client)
        waits = _waiting_on(client)[application_id]

    assert waits == {"cap": "final_validation_max", "count": 5, "max": 5}
    assert _runs(engine, application_id) == []


def test_a_fill_waiting_on_a_cap_is_the_rows_cause_until_there_is_room(
    tmp_path: Path, engine: Engine
):
    for state in ("filled", "reviewed", "reviewed", "form_checked", "form_checked"):
        _application(engine, state=state)
    application_id = _checked(engine)

    with _client(tmp_path, Chrome(_filled())) as client:
        _plan(client, application_id)
        _fills(client)
        board = client.get("/api/applications").json()
        [waiting] = [r for rows in board.values() for r in rows if r["id"] == application_id]
        with Session(engine) as session, session.begin():  # one is dropped: room
            checked = session.scalars(
                select(Application).where(Application.state == "form_checked")
            ).first()
            assert checked is not None
            move(session, checked, "dropped", Actor.CANDIDATE)
        board = client.get("/api/applications").json()
        [roomy] = [r for rows in board.values() for r in rows if r["id"] == application_id]

    assert waiting["cause"] == {"code": "cap", "count": None}
    assert roomy["cause"] is None


def test_a_fill_waiting_for_the_agents_at_work_says_how_many_work_and_the_maximum(
    tmp_path: Path, engine: Engine
):
    ids = [_checked(engine) for _ in range(3)]
    seen: list[dict[int, dict[str, Any] | None]] = []

    def during(settings: Path) -> None:
        seen.append(_waiting_on(client))
        _fills(client)  # the next agent starts while this one works

    client = _client(tmp_path, Chrome(_filled(), _filled(), during=during))

    with client:
        for application_id in ids:
            _plan(client, application_id)
        _fills(client)

    first_at_work, both_at_work = seen
    assert first_at_work == {i: None for i in ids}  # one agent of two: room
    assert both_at_work[ids[2]] == {"cap": "filling_agents_max", "count": 2, "max": 2}
    assert both_at_work[ids[0]] is both_at_work[ids[1]] is None  # they work: nothing to wait for


def test_a_fill_with_room_says_nothing_and_starts_at_the_next_ask(tmp_path: Path, engine: Engine):
    _application(engine, state="reviewed")
    application_id = _checked(engine)
    backend = Chrome(_filled())

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        before = _waiting_on(client)[application_id]
        _fills(client)

    assert (before, _runs(engine, application_id)) == (None, ["form_filler"])


CONTRACT: dict[str, Any] = {"label": "Contrat souhaité", "type": "select", "required": True,
                            "options": ["CDI", "CDD", "Stage"]}  # fmt: skip
HOW = {**CONTRACT, "label": "Où avez-vous vu l'offre ?", "options": ["LinkedIn", "JobTeaser"]}
REMOTE = {**CONTRACT, "label": "Télétravail", "type": "radio", "options": ["Oui", "Non"]}
CHOOSING = [NAME, CV, CONTRACT, HOW, REMOTE]  # choice fields 2, 3 and 4
BLANK = {"options": None, "rests_on": None}  # no fact settles it
PICKS = {"2": {"options": ["CDI"], "rests_on": "offer.contract_type"},
         "3": {"options": ["JobTeaser"], "rests_on": "offer.source"}, "4": BLANK}  # fmt: skip
CDI_ON_JOBTEASER = {"contract": "CDI", "source": "alert_jobteaser"}


def _choosing(engine: Engine, **offer: Any) -> int:
    """A planned application of the offer whose form has choice fields 2, 3 and 4."""
    application_id = _application(engine, state="answers_checked", read_in_chrome_at=_NOW,
                                  form_fields=CHOOSING)  # fmt: skip
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, application_id).offer_id
        session.execute(update(Offer).where(Offer.id == offer_id).values(**offer))
    return application_id


def _chose(picks: dict[str, Any]) -> AgentResult:
    return _filled().model_copy(update={"output": {**_filled().output, "choices": picks}})


def test_the_form_filler_gets_the_country_code_as_an_action_not_as_a_choice(
    tmp_path: Path, engine: Engine
):
    dial = {**CONTRACT, "label": "Indicatif de pays", "options": ["Belgique (+32)", "France (+33)"]}
    phone = {**NAME, "label": "Nº de téléphone", "type": "phone"}
    application_id = _application(engine, state="answers_checked", read_in_chrome_at=_NOW,
                                  form_fields=[dial, phone, CONTRACT])  # fmt: skip
    backend = Chrome(_chose({"2": PICKS["2"]}))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)

    [spec] = backend.specs
    sent = json.loads(spec.input)
    assert sent["choices"] == [2]
    assert [(a["field"], a["kind"], a["value"]) for a in sent["actions"]] == [
        (0, "choose", ["France (+33)"]), (1, "fill", "6 00 00 00 00"),
    ]  # fmt: skip


@pytest.mark.parametrize(("offer", "known"), [
    (CDI_ON_JOBTEASER, {"contract_type": "permanent", "source": "JobTeaser"}),
    ({"contract": "Stage", "source": "alert_google", "board": "Indeed"}, {"source": "Indeed"}),
    ({"source": "alert_google"}, {"source": "Google"}), ({"source": None}, {}),
])  # a contract the candidate does not target is not sent, nor an unknown site  # fmt: skip
def test_the_plan_runs_no_choice_agent_and_the_form_filler_gets_the_choices_and_the_facts(
    tmp_path: Path, engine: Engine, offer: dict[str, Any], known: dict[str, str]
):
    application_id = _choosing(engine, **offer)
    backend = Chrome(_chose(PICKS))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)

    [spec] = backend.specs  # the form_filler's: no filling agent ran
    sent, profile = json.loads(spec.input), load_profile(tmp_path)
    assert (spec.name, sent["choices"]) == ("form_filler", [2, 3, 4])
    assert [action["field"] for action in sent["actions"]] == [0, 1]  # none on a choice
    assert sent["fields"] == [{"field": i, **field} for i, field in enumerate(CHOOSING)]
    assert sent["facts"] == [{"id": f.id, "text": f.text} for f in prompt_facts(profile)]
    assert (sent["offer"], sent["city"]) == (known, profile.identity.city)
    assert sent["targets"]["contracts"] == ["permanent", "freelance"]
    assert sent["base_answers"].keys() == profile.base_answers.keys()
    assert "which contract the candidate seeks" in spec.system_prompt
    assert "null when no option names it" in spec.system_prompt


def test_each_pick_is_stored_with_what_it_rests_on_and_a_field_no_fact_settles_is_blank(
    tmp_path: Path, engine: Engine
):
    application_id = _choosing(engine, **CDI_ON_JOBTEASER)
    fact = prompt_facts(load_profile(tmp_path))[0]
    picks = {**PICKS, "2": {"options": ["CDI"], "rests_on": fact.id}}
    backend = Chrome(_chose(picks), during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)

    application = _get(engine, application_id)
    assert (application.state, application.fill_choices) == ("filled", [
        {"field": 2, "label": CONTRACT["label"], "options": ["CDI"], "rests_on": fact.id,
         "text": fact.text},
        {"field": 3, "label": HOW["label"], "options": ["JobTeaser"], "rests_on": "offer.source",
         "text": "JobTeaser"},
        {"field": 4, "label": REMOTE["label"], "options": None, "rests_on": None, "text": None},
    ])  # fmt: skip


@pytest.mark.parametrize("pick", [
    {"options": ["Freelance"], "rests_on": "offer.contract_type"},  # not one of its options
    {"options": ["CDI", "CDD"], "rests_on": "offer.contract_type"},  # two on a select
    {"options": ["CDI"], "rests_on": "offer.title"},  # on something it was not sent
    {"options": ["CDI"], "rests_on": None},  # on nothing
])  # fmt: skip
def test_a_pick_off_its_options_or_its_sources_fails_the_run_and_a_retry_fills_a_new_tab_once(
    tmp_path: Path, engine: Engine, pick: dict[str, Any]
):
    application_id = _choosing(engine, **CDI_ON_JOBTEASER)
    backend = Chrome(_chose({**PICKS, "2": pick}), _chose(PICKS), during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        failed = _get(engine, application_id)
        _fills(client)  # recorded as failed: not run again until « Réessayer »
        ran_before_retry = len(backend.hooks)
        retried = _plan(client, application_id)
        _fills(client)
        _fills(client)  # filled: nothing runs again

    assert (failed.state, failed.fill_error) == ("answers_checked", "fill_agent_unreadable")
    assert (failed.filled_fields, failed.fill_choices) == (None, None)
    application = _get(engine, application_id)
    assert (ran_before_retry, retried, application.state) == (1, 202, "filled")
    assert [hook["state"]["tab"] for hook in backend.hooks] == [None, None]  # each a new tab
    assert [c["options"] for c in application.fill_choices or []] == [["CDI"], ["JobTeaser"], None]
    assert [run.outcome for run in trace(engine, application.offer_id).runs[:2]] == [
        "schema_mismatch", "ok"]  # fmt: skip


def test_a_first_fill_is_told_to_upload_the_plans_cv_over_a_file_of_the_same_name(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)  # its CV field may show a CV_Jeanne_Dupont.pdf already
    backend = Chrome(_filled(), during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)

    [spec] = [spec for spec in backend.specs if spec.name == "form_filler"]
    sent, told = json.loads(spec.input), " ".join(spec.system_prompt.split())
    assert "filled_before" not in sent  # a first fill
    assert [Path(a["value"]).name for a in sent["actions"] if a["kind"] == "attach"] == [CV_NAME]
    upload = "Without filled_before, upload each attach action's file even when the field already"
    assert f"{upload} shows a file of that name" in told
