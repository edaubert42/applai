"""« Réessayer » on a form the form_filler agent filled in Chrome (ADR 0011): the candidate asks
to fill it again, and the agent fills it once more, in a new tab, with the same plan, in the real
app; the models are mocked, the hook is real."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from chrome_filling import (
    ADDRESS,
    FILLED,
    LAST,
    TAB,
    append_setting,
    ask_for_fills,
    fill_client,
    filled_result,
    open_its_tab,
)
from chrome_refilling import (
    OLD_PNG,
    OLD_TAB,
    PLAN,
    REFUSED,
    Relocking,
    fill_again,
    filled_in_chrome,
)
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_form_reader import (  # type: ignore[import-not-found]
    EXTENSION,
    FORM_HOSTS,
    Chrome,
    _app,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
)
from test_form_reader import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentError, AgentResult, FailureKind, Usage
from applai.control import supervisor
from applai.models import Application, StateChange
from applai.orchestrator import Actor, move
from applai.trace import trace

pytestmark = pytest.mark.usefixtures("profile_with_cv")

USAGE = Usage(model="claude-sonnet-5-5", duration_ms=30000, cost_usd=0.2)
REVIEWED = AgentResult(output={"problems": []}, usage=USAGE)  # no problem in the new fields


@pytest.mark.parametrize("state", ["reviewed", "form_checked", "validated"])
def test_a_form_filled_in_chrome_is_filled_again_its_send_authorization_cleared_fast_apply_stopped(
    tmp_path: Path, engine: Engine, state: str
):
    application_id = filled_in_chrome(engine, tmp_path, state)

    with fill_client(tmp_path, Chrome(), None) as client:  # without applAI's address: no run
        asked = fill_again(client, application_id)
        served = ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()

    application = _get(engine, application_id)
    first = [] if state == "validated" else [  # its first tab stays locked until a new one
        {"application_id": application_id, "tab_id": OLD_TAB, "set": True,
         **FORM_HOSTS}]  # fmt: skip
    assert (asked, served) == (204, first)
    assert (application.state, application.send_authorized_at) == (state, None)
    assert (application.fill_again_at is not None, application.fast_apply_stopped) == (
        True, "fill_again")  # fmt: skip
    assert (review["fill_again"], review["send_authorized"]) == (True, False)


@pytest.mark.parametrize("state", ["reviewed", "validated"])
def test_the_next_ask_runs_the_agent_once_in_a_new_tab_with_the_same_plan_and_moves_the_lock(
    tmp_path: Path, engine: Engine, state: str
):
    append_setting(tmp_path, "final_validation_max: 1\n")  # this application alone waits for it
    application_id = filled_in_chrome(engine, tmp_path, state)
    relocking = Relocking(application_id)
    backend = Chrome(filled_result(), REVIEWED, during=relocking)

    with fill_client(tmp_path, backend) as client:
        relocking.client = client
        fill_again(client, application_id)
        ask_for_fills(client)
        ask_for_fills(client)  # the next minute's ask: filled again, nothing runs
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()

    [hook] = backend.hooks
    [spec] = [spec for spec in backend.specs if spec.name == "form_filler"]
    sent = json.loads(spec.input)
    assert hook["state"]["tab"] is None  # a new tab, never the first one
    assert [{**a, "value": "cv"} if a["kind"] == "attach" else a for a in sent["actions"]] == PLAN
    assert relocking.posted == [204, 204]
    assert relocking.status == [{"status": "set", "tab_id": TAB}]  # the agent may act there
    assert locks == [{"application_id": application_id, "tab_id": TAB, "set": True, **FORM_HOSTS}]


def test_a_validated_form_read_by_the_extension_filled_again_is_locked_until_final_validation(
    tmp_path: Path, engine: Engine
):
    application_id = filled_in_chrome(engine, tmp_path, "validated", read=False)
    relocking = Relocking(application_id)
    backend = Chrome(filled_result(), REVIEWED, during=relocking)

    with fill_client(tmp_path, backend) as client:
        relocking.client = client
        fill_again(client, application_id)
        ask_for_fills(client)
        locked = client.get("/api/browser/locks", headers=EXTENSION).json()
        stale = client.post(f"/api/browser/locks/{application_id}/failure",
                            json={"tab_id": OLD_TAB}, headers=EXTENSION).status_code  # fmt: skip
        validated = client.post(f"/api/applications/{application_id}/validate-and-authorize",
                                json={"state": "reviewed"}).status_code  # fmt: skip
        lifted = client.get("/api/browser/locks", headers=EXTENSION).json()

    assert relocking.posted == [204, 204]
    assert relocking.status == [{"status": "set", "tab_id": TAB}]  # the agent may act there
    assert locked == [{"application_id": application_id, "tab_id": TAB, "set": True, **FORM_HOSTS}]
    assert stale == 409  # the first tab's lifted lock is never revived
    assert (validated, lifted) == (204, [])  # the candidate's final validation lifts it


@pytest.mark.parametrize("state", ["reviewed", "form_checked", "validated"])
def test_a_form_filled_again_replaces_its_fields_and_screenshot_and_is_reviewed_again(
    tmp_path: Path, engine: Engine, state: str
):
    application_id = filled_in_chrome(engine, tmp_path, state)
    relocking = Relocking(application_id)
    backend = Chrome(filled_result(), REVIEWED, during=relocking)

    with fill_client(tmp_path, backend) as client:
        relocking.client = client
        fill_again(client, application_id)
        ask_for_fills(client)
        shown = client.get(f"/api/applications/{application_id}/screenshot").content
        review = client.get(f"/api/applications/{application_id}/review").json()

    application = _get(engine, application_id)
    assert (application.state, application.filled_fields, shown) == ("reviewed", FILLED, LAST)
    assert (application.fill_again_at, application.fill_error) == (None, None)
    assert (review["problems"], review["fill_again"]) == ([], False)  # the old ones dropped
    assert [spec.name for spec in backend.specs] == ["form_filler", "review"]
    with Session(engine) as session:
        moved = [(c.from_state, c.to_state, c.actor) for c in session.scalars(
            select(StateChange).where(StateChange.application_id == application_id))]  # fmt: skip
    assert moved == ([] if state == "reviewed" else [(state, "reviewed", "filling")])


FAILURES: dict[str, tuple[AgentResult | Exception, str, str]] = {
    "timeout": (AgentError("form_filler", FailureKind.TIMEOUT), "fill_agent_timeout", "timeout"),
    "chrome_not_connected": (filled_result("chrome_not_connected"), "fill_agent_chrome",
                             "chrome_not_connected"),
    "not locked": (filled_result(), "fill_agent_failed", "not_locked"),
}  # fmt: skip


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("state", ["reviewed", "validated"])
def test_a_failed_fill_again_shows_its_code_moves_nothing_never_runs_by_itself_and_retries_safely(
    tmp_path: Path, engine: Engine, state: str, failure: str
):
    result, code, outcome = FAILURES[failure]
    application_id = filled_in_chrome(engine, tmp_path, state)
    relocking = Relocking(application_id, unlocked=1 if failure == "not locked" else 0)
    backend = Chrome(result, filled_result(), REVIEWED, during=relocking)
    app = _app(tmp_path, backend, ADDRESS)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        relocking.client = client
        fill_again(client, application_id)
        ask_for_fills(client)
        later = lambda: datetime.now(UTC) + timedelta(minutes=10)  # noqa: E731
        supervisor.tick(engine, tmp_path, app.state.watch.runner, later)
        ask_for_fills(client)
        failed = _get(engine, application_id)
        review = client.get(f"/api/applications/{application_id}/review").json()
        shown = client.get(f"/api/applications/{application_id}/screenshot").content
        ran = len(backend.hooks)
        retried = fill_again(client, application_id)
        ask_for_fills(client)

    assert (failed.state, failed.filled_fields, shown) == (state, REFUSED, OLD_PNG)
    assert (failed.fill_error, failed.fill_again_at is not None) == (code, True)
    assert (review["fill_error"], review["fill_again"]) == (code, True)
    assert (ran, retried) == (1, 204)  # never run again by itself
    assert [hook["state"]["tab"] for hook in backend.hooks] == [None, None]  # each a new tab
    application = _get(engine, application_id)
    assert (application.state, application.filled_fields) == ("reviewed", FILLED)
    runs = trace(engine, application.offer_id).runs
    assert [(run.agent, run.outcome) for run in runs[:2]] == [
        ("form_filler", outcome), ("form_filler", "ok")]  # fmt: skip


def _sent_meanwhile(engine: Engine, application_id: int) -> Callable[[Path], None]:
    """The candidate sends the application while the agent fills: the lock is lifted, the
    extension closes the tab, and the agent takes no screenshot."""

    def during(settings: Path) -> None:
        open_its_tab(settings)
        with Session(engine) as session, session.begin():
            move(session, session.get_one(Application, application_id), "sent", Actor.CANDIDATE)

    return during


@pytest.mark.parametrize(
    "result",
    [filled_result(), AgentError("form_filler", FailureKind.TIMEOUT)],
    ids=["no screenshot", "timeout"],
)
def test_a_run_whose_application_was_sent_meanwhile_is_moved_on_not_a_failure(
    tmp_path: Path, engine: Engine, result: AgentResult | Exception
):
    application_id = filled_in_chrome(engine, tmp_path, "validated")
    backend = Chrome(result, during=_sent_meanwhile(engine, application_id))

    with fill_client(tmp_path, backend) as client:
        fill_again(client, application_id)
        ask_for_fills(client)
        ask_for_fills(client)  # sent: nothing to fill any more, no second run
        agents = client.get("/api/services").json()["agents"]

    application = _get(engine, application_id)
    assert (application.state, application.fill_error) == ("sent", None)
    assert [run.outcome for run in trace(engine, application.offer_id).runs] == ["moved_on"]
    assert len(backend.hooks) == 1
    assert [a["state"] for a in agents if a["id"] == "form_filler"] == ["green"]


def test_a_run_ending_without_a_screenshot_on_an_application_still_waiting_is_a_failure(
    tmp_path: Path, engine: Engine
):
    application_id = filled_in_chrome(engine, tmp_path, "validated")
    backend = Chrome(filled_result(), during=lambda settings: open_its_tab(settings))

    with fill_client(tmp_path, backend) as client:
        fill_again(client, application_id)
        ask_for_fills(client)

    application = _get(engine, application_id)
    assert application.fill_error == "fill_agent_no_screenshot"
    assert [run.outcome for run in trace(engine, application.offer_id).runs] == ["no_screenshot"]
