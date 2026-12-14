"""« Repêcher » a dropped application: the candidate takes it back to the state it left when
dropped, and its drop no longer counts as a correction. Through the real app."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event
from sqlalchemy.orm import Session
from test_final_validation import (  # type: ignore[import-not-found]
    _app,  # pyright: ignore[reportPrivateUsage]
    _state_and_labels,  # pyright: ignore[reportPrivateUsage]
)
from test_final_validation import client as client  # type: ignore[import-not-found]  # fixture
from test_final_validation import data_dir as data_dir  # type: ignore[import-not-found]  # fixture
from test_final_validation import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.models import Application
from applai.orchestrator import Actor, TransitionError, move

NOW = datetime(2026, 12, 14, 9, 0)


def _drop(client: TestClient, application_id: int, reasons: list[str]) -> int:
    url = f"/api/applications/{application_id}/drop"
    return client.post(url, json={"reasons": reasons}).status_code


def _rescue(client: TestClient, application_id: int) -> int:
    return client.post(f"/api/applications/{application_id}/rescue").status_code


def _moves(engine: Engine, application_id: int) -> list[tuple[str | None, str, str]]:
    return [
        (c.from_state, c.to_state, c.actor) for c in _state_and_labels(engine, application_id)[1]
    ]


def _application_level(client: TestClient) -> tuple[int, int]:
    [level] = [
        x for x in client.get("/api/control").json()["levels"] if x["level"] == "application"
    ]
    return level["labels"], level["corrections"]


def test_an_application_dropped_from_drafted_is_rescued_back_to_drafted_by_the_candidate(
    engine: Engine, client: TestClient
):
    application_id = _app(engine, state="drafted")
    with Session(engine) as session, session.begin():  # fast apply, given before the drop
        session.get_one(Application, application_id).fast_apply_at = NOW
    assert _drop(client, application_id, ["salary"]) == 204

    rescued = _rescue(client, application_id)

    state, _, labels = _state_and_labels(engine, application_id)
    assert (rescued, state) == (204, "drafted")
    assert _moves(engine, application_id) == [
        ("drafted", "dropped", "candidate"), ("dropped", "drafted", "candidate")
    ]  # fmt: skip
    assert [(x.decision, x.reasons) for x in labels] == [("dropped", ["salary"])]
    with Session(engine) as session:  # it passes every gate by the candidate's hand (ADR 0003)
        application = session.get_one(Application, application_id)
        assert (application.fast_apply_at, application.send_authorized_at) == (None, None)
    board = client.get("/api/applications").json()
    assert [(r["id"], r["reasons"]) for r in board["waiting"]] == [(application_id, [])]
    assert board["dropped"] == []


@pytest.mark.parametrize("actor", [a for a in Actor if a != Actor.CANDIDATE])
def test_only_the_candidate_rescues(engine: Engine, client: TestClient, actor: Actor):
    application_id = _app(engine, state="drafted")
    assert _drop(client, application_id, ["salary"]) == 204

    with Session(engine) as session:
        application = session.get_one(Application, application_id)
        with pytest.raises(TransitionError):
            move(session, application, "drafted", actor)

    assert _state_and_labels(engine, application_id)[0] == "dropped"
    assert len(_moves(engine, application_id)) == 1


@pytest.mark.parametrize(
    "gate", ["answers-checked", "reopen-answers", "form-checked", "validate", "sent"]
)
def test_no_gate_takes_a_dropped_application_only_the_rescue_does(
    engine: Engine, client: TestClient, gate: str
):
    application_id = _app(engine, state="form_checked")
    assert _drop(client, application_id, ["salary"]) == 204

    refused = client.post(f"/api/applications/{application_id}/{gate}").status_code

    assert (refused, _state_and_labels(engine, application_id)[0]) == (409, "dropped")
    assert len(_moves(engine, application_id)) == 1


@pytest.mark.parametrize("state", ["created", "drafted", "validated", "sent", "refused"])
def test_an_application_not_dropped_answers_409_and_does_not_change(
    engine: Engine, client: TestClient, state: str
):
    application_id = _app(engine, state=state)

    refused = _rescue(client, application_id)

    assert (refused, _state_and_labels(engine, application_id)) == (409, (state, [], []))


def test_a_missing_foreign_or_cross_site_rescue_is_refused(engine: Engine, client: TestClient):
    foreign = _app(engine, state="dropped", user_id=2)
    guarded = _app(engine, state="drafted")
    assert _drop(client, guarded, ["salary"]) == 204
    url = f"/api/applications/{guarded}/rescue"

    assert (_rescue(client, foreign), _rescue(client, 99999)) == (404, 404)
    assert client.post(url, headers={"Origin": "https://evil.example"}).status_code == 403
    assert _state_and_labels(engine, guarded)[0] == "dropped"


def test_a_rescued_application_is_then_recorded_sent_outside_applai(
    engine: Engine, client: TestClient
):
    application_id = _app(engine, state="form_captured")
    assert _drop(client, application_id, ["company"]) == 204
    assert _rescue(client, application_id) == 204

    sent = client.post(f"/api/applications/{application_id}/sent-outside").status_code

    state, changes, labels = _state_and_labels(engine, application_id)
    assert (sent, state, changes[-1].from_state) == (204, "sent", "form_captured")
    assert labels[-1].reasons == ["outside_applai"]
    board = client.get("/api/applications").json()
    assert [(r["id"], r["sent_outside"]) for r in board["sent"]] == [(application_id, True)]


def test_a_rescued_drop_keeps_its_label_but_no_longer_counts_as_a_correction(
    engine: Engine, client: TestClient
):
    application_id = _app(engine, state="form_checked")
    assert client.post(f"/api/applications/{application_id}/validate").status_code == 204
    before = _application_level(client)
    assert _drop(client, application_id, ["salary"]) == 204
    dropped = _application_level(client)

    assert _rescue(client, application_id) == 204

    _, _, labels = _state_and_labels(engine, application_id)
    assert (before, dropped, _application_level(client)) == ((1, 0), (1, 1), (1, 0))
    assert [(x.decision, x.reasons, x.correction) for x in labels] == [
        ("validated", [], False), ("dropped", ["salary"], False)
    ]  # fmt: skip
    assert _state_and_labels(engine, application_id)[0] == "validated"


def test_the_trace_shows_the_rescue_with_no_label_of_its_own(engine: Engine, client: TestClient):
    application_id = _app(engine, state="form_checked")
    assert client.post(f"/api/applications/{application_id}/validate").status_code == 204
    assert _drop(client, application_id, ["salary"]) == 204
    assert _rescue(client, application_id) == 204

    steps = client.get(f"/api/applications/{application_id}/trace").json()["steps"]

    assert [(s["to_state"], s["decision"], s["reasons"]) for s in steps] == [
        ("validated", "validated", []), ("dropped", "dropped", ["salary"]),
        ("validated", None, []),
    ]  # fmt: skip


def test_a_second_drop_after_a_rescue_counts_and_shows_its_own_reasons(
    engine: Engine, client: TestClient
):
    application_id = _app(engine, state="drafted")
    assert _drop(client, application_id, ["salary"]) == 204
    assert _rescue(client, application_id) == 204

    assert _drop(client, application_id, ["company"]) == 204

    _, _, labels = _state_and_labels(engine, application_id)
    assert [(x.reasons, x.correction) for x in labels] == [(["salary"], False), (["company"], True)]
    board = client.get("/api/applications").json()
    assert [(r["id"], r["reasons"]) for r in board["dropped"]] == [(application_id, ["company"])]


def test_two_overlapping_rescues_leave_one_state_change(engine: Engine, client: TestClient):
    application_id = _app(engine, state="reviewed")
    assert _drop(client, application_id, ["salary"]) == 204
    both_read = threading.Barrier(2, timeout=10)

    def moving(_: Any, __: Any, statement: str, *___: Any) -> None:
        if statement.startswith("UPDATE applications SET state"):
            both_read.wait()  # neither moves it before both have read dropped

    engine_of_app = client.app.state.engine  # type: ignore[attr-defined]
    event.listen(engine_of_app, "before_cursor_execute", moving)
    try:
        with ThreadPoolExecutor(2) as pool:
            calls = [pool.submit(_rescue, client, application_id) for _ in range(2)]
            answers = sorted(call.result(30) for call in calls)
    finally:
        event.remove(engine_of_app, "before_cursor_execute", moving)

    assert answers == [204, 409]
    assert _state_and_labels(engine, application_id)[0] == "reviewed"
    assert _moves(engine, application_id) == [
        ("reviewed", "dropped", "candidate"), ("dropped", "reviewed", "candidate")
    ]  # fmt: skip
