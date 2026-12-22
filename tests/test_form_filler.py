"""Filling in Chrome: a form the form_reader read is filled by the form_filler agent through
Claude in Chrome (ADR 0011), in the real app; the models are mocked, the hook is real."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from choice_fields import (
    CDI_ON_JOBTEASER,
    CHOOSING,
    CONTRACT,
    HOW,
    PICKS,
    REMOTE,
    choosing_application,
    chose_picks,
)
from chrome_filling import (
    ADDRESS,
    CV_NAME,
    FILLED,
    LAST,
    LOCALES,
    NOW,
    REPOSITORY,
    TAB,
    append_setting,
    ask_for_fills,
    checked_application,
    fill_client,
    filled_result,
    open_its_tab,
    opens_its_tab,
    path_refused,
    plan_fill,
    take_screenshots,
)
from chrome_reading import (
    EXTENSION,
    FORM,
    FORM_HOSTS,
    LINKEDIN,
    NAME,
    OFFER,
    Chrome,
    add_application,
    chrome_app,
    get_application,
)
from chrome_reading import engine as engine  # fixture
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from helpers import EXTENSION_ID
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, Usage
from applai.chrome.settings import STATE
from applai.control import supervisor
from applai.form import form_filler
from applai.models import AgentRun, Application, StateChange, Supervision
from applai.offers.triage import prompt_facts
from applai.orchestrator import Actor, move
from applai.profile import load_profile
from applai.trace import trace

pytestmark = pytest.mark.usefixtures("profile_with_cv")


@pytest.mark.parametrize(("form_url", "offer_url", "host"), [
    (FORM, OFFER, "careers.brightlake.example"), (None, LINKEDIN, "www.linkedin.com"),
    (None, OFFER, "jobs.example.org")])  # a form « Postuler » opened in the page  # fmt: skip
def test_a_planned_form_read_in_chrome_is_filled_by_the_agent_in_a_new_tab_with_its_files(
    tmp_path: Path, engine: Engine, form_url: str | None, offer_url: str, host: str
):
    application_id = checked_application(engine, offer_url, form_url=form_url)
    refused: list[bool] = []

    def during(settings: Path) -> None:  # the agent tries its copy, then any other file
        open_its_tab(settings)
        copy = json.loads((settings.parent / STATE).read_text())["uploads"][0]
        others = (tmp_path / "cv.pdf", settings.parent / STATE, Path(copy).parent.parent / "x")
        refused.extend(path_refused(settings, str(path)) for path in (copy, *others))

    backend = Chrome(filled_result(), during=during)

    with fill_client(tmp_path, backend) as client:
        planned = plan_fill(client, application_id)
        served = ask_for_fills(client)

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
    application_id = checked_application(
        engine, read=False
    )  # read before the agents read every form
    backend = Chrome(filled_result(), during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()

    application = get_application(engine, application_id)
    assert (application.state, application.filled_fields) == ("filled", FILLED)
    assert _runs(engine, application_id)[0] == "form_filler"
    assert locks == [{"application_id": application_id, "tab_id": TAB, "set": True, **FORM_HOSTS}]


OTHER_TAB = 7  # the tab another application's agent filled, locked
_LOCK = {"tab_id": OTHER_TAB, "set": True, **FORM_HOSTS}


def _locked_elsewhere(engine: Engine) -> int:
    """A filled application whose tab the extension locked."""
    return add_application(engine, state="filled", lock_tab=OTHER_TAB, lock_set_at=NOW)


def _locks_of(engine: Engine) -> list[tuple[int | None, datetime | None]]:
    with Session(engine) as session:
        return [(a.lock_tab, a.lock_set_at) for a in session.scalars(
            select(Application).order_by(Application.id))]  # fmt: skip


def test_the_ask_for_the_locks_starts_the_agent_and_answers_as_before_it(
    tmp_path: Path, engine: Engine
):
    other = _locked_elsewhere(engine)
    application_id = checked_application(engine)

    def during(settings: Path) -> None:  # its tab opened, then locked by the extension
        open_its_tab(settings)
        with Session(engine) as session, session.begin():
            application = session.get_one(Application, application_id)
            application.lock_tab, application.lock_set_at = TAB, NOW
        take_screenshots(settings)

    with fill_client(tmp_path, Chrome(filled_result(), during=during)) as client:
        plan_fill(client, application_id)
        asked = ask_for_fills(client)
        then = ask_for_fills(client)
        gone = [client.get("/api/browser/fills", headers=EXTENSION).status_code,
                client.post(f"/api/browser/fills/{application_id}/failure", headers=EXTENSION,
                            json={"reason": "not_filled"}).status_code]  # fmt: skip

    assert asked == [{"application_id": other, **_LOCK}]  # what it answered before the agent
    assert get_application(engine, application_id).filled_fields == FILLED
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
    application_id = checked_application(engine)
    if failure == "cap unreadable":
        append_setting(tmp_path, "filling_agents_max: 0\n")
    app = chrome_app(tmp_path, Chrome(filled_result(), during=opens_its_tab(engine)), ADDRESS)
    before = _locks_of(engine)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        plan_fill(client, application_id)
        runner: AgentRunner = app.state.watch.runner
        if failure == "lock held":  # another run holds the agent on it
            with runner.lock("form_filler", application_id=application_id):
                asked = ask_for_fills(client)
        else:
            asked = ask_for_fills(client)
        failed = (
            _locks_of(engine),
            get_application(engine, application_id),
            _runs(engine, application_id),
        )
        if failure == "cap unreadable":  # fixed, then « Réessayer », as the error says
            (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
            plan_fill(client, application_id)
        ask_for_fills(client)

    locks, stayed, runs = failed
    assert asked == [{"application_id": other, **_LOCK}]
    assert (locks, stayed.state, runs) == (before, "answers_checked", [])
    assert stayed.fill_error == ("fill_agent_settings" if failure == "cap unreadable" else None)
    assert get_application(engine, application_id).state == "filled"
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
    application_id = add_application(engine, state="answers_checked", form_fields=[NAME],
                                  read_in_chrome_at=at)  # fmt: skip
    backend = Chrome(filled_result())

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)

    [hook] = backend.hooks
    assert (hook["state"]["uploads"], hook["cwd"], hook["readable"]) == ([], None, None)
    assert json.loads(backend.specs[0].input)["cv"] is None


def test_a_refused_upload_is_kept_on_its_field_the_review_flags_it_and_it_is_filled_again(
    tmp_path: Path, engine: Engine
):
    application_id = checked_application(engine)
    refused = [FILLED[0], {"field": 1, "value": None, "file": None, "unfilled": "refused"}]
    usage = Usage(model="claude-sonnet-5-5", duration_ms=95000, cost_usd=0.61)
    no_problem = AgentResult(output={"problems": []}, usage=usage)
    backend = Chrome(AgentResult(output={"fields": refused, "error": None, "unread_fields": []},
                             usage=usage),
                     no_problem, filled_result(), no_problem,
                     during=opens_its_tab(engine))  # fmt: skip

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        stayed = get_application(engine, application_id)
        again = client.post(f"/api/applications/{application_id}/fill-again").status_code
        ask_for_fills(client)  # « Remplir à nouveau »: the next ask runs the agent once more
        reviewed = client.get(f"/api/applications/{application_id}/review").json()

    assert (stayed.state, stayed.filled_fields) == ("reviewed", refused)
    [cv] = [field for field in review["fields"] if field["label"] == "CV"]
    assert (cv["unfilled"], cv["file"]) == ("refused", [])
    assert review["problems"] == [
        {"severity": "blocking", "field": "CV", "message": "required_empty"}]  # fmt: skip
    assert again == 204
    assert [spec.name for spec in backend.specs] == ["form_filler", "review"] * 2
    assert all(hook["readable"] == [f"uploads/{CV_NAME}"] for hook in backend.hooks)
    application = get_application(engine, application_id)
    assert (application.state, application.filled_fields) == ("reviewed", FILLED)
    assert (reviewed["problems"], application.fill_error) == ([], None)


def test_the_fill_is_stored_traced_reviewed_and_its_tab_locked_until_final_validation(
    tmp_path: Path, engine: Engine
):
    application_id = checked_application(engine)
    backend = Chrome(filled_result(), during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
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

    application = get_application(engine, application_id)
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
    labels = ["Nom complet", "CV"]
    to_send = [{"application_id": application_id, "url": FORM, "tab_id": TAB, "labels": labels}]
    assert (validate, lifted, sends) == (204, [], to_send)


FAILURES: dict[str, tuple[AgentResult | Exception, str, str | None]] = {
    "timeout": (AgentError("form_filler", FailureKind.TIMEOUT), "fill_agent_timeout", "timeout"),
    "chrome_not_connected": (filled_result("chrome_not_connected"), "fill_agent_chrome",
                             "chrome_not_connected"),
    "no_screenshot": (filled_result(), "fill_agent_no_screenshot", "no_screenshot"),
    "no_form": (filled_result("no_form"), "fill_agent_failed", "no_form"),
    "sign_in_needed": (filled_result("sign_in_needed"), "fill_agent_failed", "sign_in_needed"),
    "unknown": (AgentError("form_filler", FailureKind.UNKNOWN), "fill_agent_failed", "unknown"),
    "unreadable": (AgentError("form_filler", FailureKind.UNREADABLE_OUTPUT),
                   "fill_agent_unreadable", "unreadable_output"),
    "not locked": (filled_result(), "fill_agent_failed", "not_locked"),
    # the extension's code stays
    "lock failed": (filled_result(), "fill_lock_failed", "not_locked"),
    "no letter file": (filled_result(), "fill_agent_failed", None),  # before any run
}  # fmt: skip


@pytest.mark.parametrize("failure", FAILURES)
def test_a_failed_run_shows_its_code_keeps_the_state_and_is_blocked_never_run_again(
    tmp_path: Path, engine: Engine, failure: str
):
    result, code, outcome = FAILURES[failure]
    letter: dict[str, Any] = {"fill_plan": [{"field": 1, "label": "CV", "kind": "attach",
                                             "value": "cover_letter"}]}  # fmt: skip
    application_id = checked_application(engine, **(letter if outcome is None else {}))
    lock = {"not locked": "pending", "lock failed": "failed"}.get(failure)
    backend = Chrome(result, during=None if lock is None else opens_its_tab(engine, lock))
    app = chrome_app(tmp_path, backend, ADDRESS)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        if outcome is not None:
            plan_fill(client, application_id)
        ask_for_fills(client)
        later: Callable[[], datetime] = lambda: datetime.now(UTC) + timedelta(minutes=10)  # noqa: E731
        supervisor.tick(engine, tmp_path, app.state.watch.runner, later)
        supervisor.tick(engine, tmp_path, app.state.watch.runner, later)
        ask_for_fills(client)
        [row] = client.get("/api/applications").json()["in_progress"]
        agents = client.get("/api/services").json()["agents"]

    application = get_application(engine, application_id)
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
    application_id = checked_application(engine, read=read)
    runs = iter([None, opens_its_tab(engine)])  # the first run reaches no browser

    def during(settings: Path) -> None:
        if (run := next(runs)) is not None:
            run(settings)

    backend = Chrome(filled_result("chrome_not_connected"), filled_result(), during=during)
    with fill_client(tmp_path, backend, None) as client:  # without applAI's address: no run
        plan_fill(client, application_id)
        ask_for_fills(client)
    app = chrome_app(tmp_path, backend, ADDRESS)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        runner = app.state.watch.runner
        with (runner.lock("form_filler", application_id=application_id + 1),
              runner.lock("form_filler", application_id=application_id + 2)):  # fmt: skip
            ask_for_fills(client)  # two other runs hold the agent: this one waits
        waited = len(backend.hooks)
        ask_for_fills(client)
        failed = get_application(engine, application_id).fill_error
        retried = plan_fill(client, application_id)
        ask_for_fills(client)
        ask_for_fills(client)  # the next minute's ask: the form is filled, nothing runs again

    application = get_application(engine, application_id)
    assert (waited, failed, retried, application.state) == (0, "fill_agent_chrome", 202, "filled")
    first, second = backend.hooks
    assert (first["state"]["tab"], second["state"]["tab"]) == (None, None)  # each a new tab
    assert first["state"]["uploads"] != second["state"]["uploads"]  # each its own directory
    assert [run.outcome for run in trace(engine, application.offer_id).runs[:2]] == [
        "chrome_not_connected", "ok"]  # fmt: skip


def test_a_screenshot_write_failure_rolls_back_records_the_error_and_retries_cleanly(
    tmp_path: Path, engine: Engine
):
    application_id = checked_application(engine)
    blocker = tmp_path / "applications" / str(application_id) / "filled.png"
    blocker.mkdir(parents=True)  # makes write_bytes raise IsADirectoryError (OSError)
    backend = Chrome(filled_result(), filled_result(), during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        failed = get_application(engine, application_id)
        ask_for_fills(client)  # recorded as failed: not run again until « Réessayer »
        ran_before_retry = len(backend.hooks)
        blocker.rmdir()
        retried = plan_fill(client, application_id)
        ask_for_fills(client)

    application = get_application(engine, application_id)
    assert (failed.state, failed.filled_fields, failed.fill_error) == (
        "answers_checked", None, "fill_agent_failed")  # fmt: skip
    assert (ran_before_retry, retried, application.state) == (1, 202, "filled")
    assert [run.outcome for run in trace(engine, application.offer_id).runs[:2]] == [
        "unexpected", "ok"]  # fmt: skip


def test_a_form_filled_in_chrome_says_so_on_its_review_while_one_read_by_the_extension_does_not(
    tmp_path: Path, engine: Engine
):
    in_chrome, by_extension = checked_application(engine), checked_application(engine, read=False)

    with fill_client(tmp_path, Chrome()) as client:
        flags = [client.get(f"/api/applications/{i}/review").json()["filled_in_chrome"]
                 for i in (in_chrome, by_extension)]  # fmt: skip

    assert flags == [True, False]


def test_a_failure_after_the_run_returned_is_the_run_outcome_too_and_a_retry_is_safe(
    tmp_path: Path, engine: Engine
):
    application_id = checked_application(engine)
    opens = opens_its_tab(engine)
    broken = iter([True, False])

    def during(settings: Path) -> None:
        opens(settings)
        if next(broken):  # the hook state is unreadable once the agent is done
            (settings.parent / STATE).write_text("not json")

    backend = Chrome(filled_result(), filled_result(), during=during)
    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        failed = get_application(engine, application_id)
        ask_for_fills(client)  # recorded as failed: not run again until « Réessayer »
        ran_before_retry = len(backend.hooks)
        retried = plan_fill(client, application_id)
        ask_for_fills(client)

    application = get_application(engine, application_id)
    assert (failed.state, failed.fill_error) == ("answers_checked", "fill_agent_failed")
    assert (ran_before_retry, retried, application.state) == (1, 202, "filled")
    assert [run.outcome for run in trace(engine, application.offer_id).runs[:2]] == [
        "unexpected", "ok"]  # fmt: skip


class Asking:
    """While each agent works, the extension asks for fills again, the next minute's ask."""

    def __init__(self) -> None:
        self.client: TestClient | None = None
        self.now = self.most = 0

    def __call__(self, settings: Path) -> None:
        assert self.client is not None
        self.now += 1
        self.most = max(self.most, self.now)
        ask_for_fills(self.client)
        self.now -= 1


def _runs(engine: Engine, application_id: int) -> list[str]:
    return [
        run.agent for run in trace(engine, get_application(engine, application_id).offer_id).runs
    ]


@pytest.mark.parametrize(("line", "at_once"), [("", 2), ("filling_agents_max: 3\n", 3)])
def test_at_most_n_agents_fill_at_once_and_the_next_application_waits_its_turn(
    tmp_path: Path, engine: Engine, line: str, at_once: int
):
    append_setting(tmp_path, line)
    ids = [checked_application(engine) for _ in range(at_once + 1)]
    asking = Asking()
    backend = Chrome(*[filled_result()] * (at_once + 1), during=asking)

    with fill_client(tmp_path, backend) as client:
        asking.client = client
        for application_id in ids:
            plan_fill(client, application_id)
        ask_for_fills(client)
        last_waited = (_runs(engine, ids[-1]), get_application(engine, ids[-1]).fill_error)
        ask_for_fills(client)  # the agents are done: its turn

    assert asking.most == at_once
    assert [_runs(engine, i) for i in ids[:-1]] == [["form_filler"]] * at_once  # in their order
    assert (last_waited, _runs(engine, ids[-1])) == (([], None), ["form_filler"])


@pytest.mark.parametrize("decision", ["validate", "drop"])
def test_no_agent_starts_while_m_applications_wait_for_final_validation_until_one_leaves(
    tmp_path: Path, engine: Engine, decision: str
):
    waiting = [add_application(engine, state=s) for s in
               ("filled", "reviewed", "reviewed", "form_checked", "form_checked")]  # fmt: skip
    application_id = checked_application(engine)
    backend = Chrome(filled_result())

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        ask_for_fills(client)
        held = (len(backend.hooks), get_application(engine, application_id).fill_error)
        body = {"reasons": ["salary"]} if decision == "drop" else None
        decided = client.post(f"/api/applications/{waiting[-1]}/{decision}", json=body)
        ask_for_fills(client)

    assert held == (0, None)
    assert (decided.status_code, len(backend.hooks)) == (204, 1)


def test_an_agent_at_work_counts_against_the_cap_set_in_the_settings(
    tmp_path: Path, engine: Engine
):
    append_setting(tmp_path, "final_validation_max: 2\n")
    add_application(engine, state="reviewed")
    first, second = checked_application(engine), checked_application(engine)
    asking = Asking()
    backend = Chrome(filled_result(), during=asking)

    with fill_client(tmp_path, backend) as client:
        asking.client = client
        plan_fill(client, first)
        plan_fill(client, second)
        ask_for_fills(client)  # one reviewed, one at work: the cap of 2 is reached

    assert (asking.most, _runs(engine, first), _runs(engine, second)) == (1, ["form_filler"], [])


def test_an_invalid_cap_setting_shows_on_the_application_and_a_retry_once_fixed_fills_it(
    tmp_path: Path, engine: Engine
):
    append_setting(tmp_path, "filling_agents_max: 0\n")
    application_id = checked_application(engine)
    backend = Chrome(filled_result())

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        ask_for_fills(client)
        [row] = client.get("/api/applications").json()["in_progress"]
        ran = len(backend.hooks)
        (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
        retried = plan_fill(client, application_id)
        ask_for_fills(client)

    assert (row["state"], row["fill_error"], ran) == ("answers_checked", "fill_agent_settings", 0)
    assert (retried, len(backend.hooks)) == (202, 1)
    for language in ("fr", "en"):
        words = json.loads((LOCALES / f"{language}.json").read_text())
        assert "message.fill_agent_settings" in words


def test_a_failed_write_of_the_settings_error_leaves_no_lock_and_a_retry_fills(
    tmp_path: Path, engine: Engine
):
    append_setting(tmp_path, "filling_agents_max: 0\n")
    application_id = checked_application(engine)
    backend = Chrome(filled_result())
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TRIGGER no_error BEFORE UPDATE OF fill_error ON applications "
            "BEGIN SELECT RAISE(ABORT, 'disk full'); END"
        )

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        with pytest.raises(Exception, match="disk full"):
            ask_for_fills(client)
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TRIGGER no_error")
        (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
        ask_for_fills(client)

    assert (
        get_application(engine, application_id).fill_error != "fill_agent_settings",
        len(backend.hooks),
    ) == (True, 1)


def test_the_board_says_each_application_s_agent_state(tmp_path: Path, engine: Engine):
    running, waiting = checked_application(engine), checked_application(engine)
    to_validate = add_application(engine, state="reviewed", read_in_chrome_at=NOW)
    by_extension = checked_application(
        engine, read=False
    )  # read by the extension: filled by the agent too
    validate_too = add_application(engine, state="reviewed")
    seen: list[dict[int, str | None]] = []
    client = fill_client(tmp_path, Chrome(filled_result(), during=lambda _: seen.append(states())))

    def states() -> dict[int, str | None]:
        board = client.get("/api/applications").json()
        return {row["id"]: row["agent_state"] for group in board.values() for row in group}

    with client:
        for application_id in (running, waiting, by_extension):
            plan_fill(client, application_id)
        ask_for_fills(client)

    assert seen == [{running: "running", waiting: "waiting", to_validate: "to_validate",
                     by_extension: "waiting", validate_too: "to_validate"}]  # fmt: skip


def test_one_application_never_has_two_agents_and_a_retry_after_a_crash_starts_one(
    tmp_path: Path, engine: Engine
):
    application_id = checked_application(engine, fill_plan=[])
    with Session(engine) as session, session.begin():  # applAI stopped during its run
        session.add(AgentRun(user_id=1, offer_id=get_application(engine, application_id).offer_id,
                             application_id=application_id, agent="form_filler", model="m",
                             started_at=NOW, duration_ms=0,
                             outcome="running"))  # fmt: skip
    asking = Asking()
    backend = Chrome(filled_result(), filled_result(), during=asking)

    with fill_client(tmp_path, backend) as client:
        asking.client = client
        crashed = get_application(engine, application_id).fill_error
        ask_for_fills(client)
        retried = [plan_fill(client, application_id), plan_fill(client, application_id)]
        ask_for_fills(client)
        ask_for_fills(client)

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
        add_application(engine, state=state)
    application_id = checked_application(engine)

    with fill_client(tmp_path, Chrome(filled_result())) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        waits = _waiting_on(client)[application_id]

    assert waits == {"cap": "final_validation_max", "count": 5, "max": 5}
    assert _runs(engine, application_id) == []


def test_a_fill_waiting_on_a_cap_is_the_rows_cause_until_there_is_room(
    tmp_path: Path, engine: Engine
):
    for state in ("filled", "reviewed", "reviewed", "form_checked", "form_checked"):
        add_application(engine, state=state)
    application_id = checked_application(engine)

    with fill_client(tmp_path, Chrome(filled_result())) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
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
    ids = [checked_application(engine) for _ in range(3)]
    seen: list[dict[int, dict[str, Any] | None]] = []

    def during(settings: Path) -> None:
        seen.append(_waiting_on(client))
        ask_for_fills(client)  # the next agent starts while this one works

    client = fill_client(tmp_path, Chrome(filled_result(), filled_result(), during=during))

    with client:
        for application_id in ids:
            plan_fill(client, application_id)
        ask_for_fills(client)

    first_at_work, both_at_work = seen
    assert first_at_work == {i: None for i in ids}  # one agent of two: room
    assert both_at_work[ids[2]] == {"cap": "filling_agents_max", "count": 2, "max": 2}
    assert both_at_work[ids[0]] is both_at_work[ids[1]] is None  # they work: nothing to wait for


def test_a_fill_with_room_says_nothing_and_starts_at_the_next_ask(tmp_path: Path, engine: Engine):
    add_application(engine, state="reviewed")
    application_id = checked_application(engine)
    backend = Chrome(filled_result())

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        before = _waiting_on(client)[application_id]
        ask_for_fills(client)

    assert (before, _runs(engine, application_id)) == (None, ["form_filler"])


def test_the_form_filler_gets_the_country_code_as_an_action_not_as_a_choice(
    tmp_path: Path, engine: Engine
):
    dial = {**CONTRACT, "label": "Indicatif de pays", "options": ["Belgique (+32)", "France (+33)"]}
    phone = {**NAME, "label": "Nº de téléphone", "type": "phone"}
    application_id = add_application(engine, state="answers_checked", read_in_chrome_at=NOW,
                                  form_fields=[dial, phone, CONTRACT])  # fmt: skip
    backend = Chrome(chose_picks({"2": PICKS["2"]}))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)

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
    application_id = choosing_application(engine, **offer)
    backend = Chrome(chose_picks(PICKS))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)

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
    application_id = choosing_application(engine, **CDI_ON_JOBTEASER)
    fact = prompt_facts(load_profile(tmp_path))[0]
    picks = {**PICKS, "2": {"options": ["CDI"], "rests_on": fact.id}}
    backend = Chrome(chose_picks(picks), during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)

    application = get_application(engine, application_id)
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
    application_id = choosing_application(engine, **CDI_ON_JOBTEASER)
    backend = Chrome(
        chose_picks({**PICKS, "2": pick}), chose_picks(PICKS), during=opens_its_tab(engine)
    )

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        failed = get_application(engine, application_id)
        ask_for_fills(client)  # recorded as failed: not run again until « Réessayer »
        ran_before_retry = len(backend.hooks)
        retried = plan_fill(client, application_id)
        ask_for_fills(client)
        ask_for_fills(client)  # filled: nothing runs again

    assert (failed.state, failed.fill_error) == ("answers_checked", "fill_agent_unreadable")
    assert (failed.filled_fields, failed.fill_choices) == (None, None)
    application = get_application(engine, application_id)
    assert (ran_before_retry, retried, application.state) == (1, 202, "filled")
    assert [hook["state"]["tab"] for hook in backend.hooks] == [None, None]  # each a new tab
    assert [c["options"] for c in application.fill_choices or []] == [["CDI"], ["JobTeaser"], None]
    assert [run.outcome for run in trace(engine, application.offer_id).runs[:2]] == [
        "schema_mismatch", "ok"]  # fmt: skip


def test_a_first_fill_is_told_to_upload_the_plans_cv_over_a_file_of_the_same_name(
    tmp_path: Path, engine: Engine
):
    application_id = checked_application(
        engine
    )  # its CV field may show a CV_Jeanne_Dupont.pdf already
    backend = Chrome(filled_result(), during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)

    [spec] = [spec for spec in backend.specs if spec.name == "form_filler"]
    sent, told = json.loads(spec.input), " ".join(spec.system_prompt.split())
    assert "filled_before" not in sent  # a first fill
    assert [Path(a["value"]).name for a in sent["actions"] if a["kind"] == "attach"] == [CV_NAME]
    upload = "Without filled_before, upload each attach action's file even when the field already"
    assert f"{upload} shows a file of that name" in told
