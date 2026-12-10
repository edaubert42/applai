"""A sent application the company refused (#796): the move, its undo, the board and Notion."""

import itertools
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session
from test_notion import (  # type: ignore[import-not-found]
    DATA_ENGINEER,
    NOTION_YAML,
    FakeNotion,
    _row,  # pyright: ignore[reportPrivateUsage]
    _sent_application,  # pyright: ignore[reportPrivateUsage]
)
from test_notion import data_dir as data_dir  # type: ignore[import-not-found]  # fixture
from test_notion import engine as engine  # type: ignore[import-not-found]  # fixture
from test_notion import notion as notion  # type: ignore[import-not-found]  # fixture

from applai.app import create_app
from applai.models import Application, Offer, StateChange
from applai.watch.notion import (
    applied_statuses,
    last_write_status,
    record_sent,
    write_refusal_in_background,
)


@pytest.fixture
def client(
    data_dir: Path, engine: Engine, notion: FakeNotion, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setattr("applai.watch.notion.NOTION_API", notion.url)
    notion.rows = [_row(DATA_ENGINEER, "Data Engineer", "Brindille", "Candidature envoyée")]
    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _refuse(client: TestClient, app_id: int) -> int:
    return client.post(f"/api/applications/{app_id}/refusal").status_code


def _undo(client: TestClient, app_id: int) -> int:
    return client.delete(f"/api/applications/{app_id}/refusal").status_code


def _changes(engine: Engine, app_id: int) -> list[tuple[str | None, str, str]]:
    with Session(engine) as session:
        rows = session.scalars(
            select(StateChange).where(StateChange.application_id == app_id).order_by(StateChange.id)
        )
        return [(c.from_state, c.to_state, c.actor) for c in rows]


def _state(engine: Engine, app_id: int) -> str:
    with Session(engine) as session:
        return session.get_one(Application, app_id).state


def _groups(client: TestClient, app_id: int) -> list[str]:
    board = client.get("/api/applications").json()
    return [group for group, rows in board.items() if any(r["id"] == app_id for r in rows)]


def _status(notion: FakeNotion) -> str:
    return notion.rows[0]["properties"]["Statut"]["status"]["name"]


def test_refusing_a_sent_application_records_one_change_and_the_board_serves_it_in_refused(
    engine: Engine, client: TestClient
):
    app_id = _sent_application(engine, "Data Engineer", DATA_ENGINEER)

    assert _refuse(client, app_id) == 204

    assert _changes(engine, app_id) == [("sent", "refused", "candidate")]
    assert _groups(client, app_id) == ["refused"]


def test_the_undo_moves_it_back_to_sent_and_the_board_serves_it_in_sent(
    engine: Engine, client: TestClient
):
    app_id = _sent_application(engine, "Data Engineer", DATA_ENGINEER)
    assert _refuse(client, app_id) == 204

    assert _undo(client, app_id) == 204

    assert _state(engine, app_id) == "sent"
    assert _changes(engine, app_id)[-1] == ("refused", "sent", "candidate")
    assert _groups(client, app_id) == ["sent"]


@pytest.mark.parametrize("state", ["validated", "dropped", "created", "refused"])
def test_refusing_an_application_that_is_not_sent_is_a_409_that_changes_nothing(
    engine: Engine, client: TestClient, notion: FakeNotion, state: str
):
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=DATA_ENGINEER, title="Data Engineer", company="Brindille")
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state)
        session.add(application)
        session.flush()
        app_id = application.id
    before = len(notion.requests)

    assert _refuse(client, app_id) == 409
    if state == "refused":  # refused -> sent is the undo, never a send recorded again
        assert client.post(f"/api/applications/{app_id}/sent-outside").status_code == 409
    else:
        assert _undo(client, app_id) == 409

    assert _state(engine, app_id) == state and _changes(engine, app_id) == []
    assert len(notion.requests) == before
    assert _refuse(client, 999_999) == 404


def test_two_overlapping_refusals_leave_one_change_and_the_application_refused(
    engine: Engine, client: TestClient
):
    app_id = _sent_application(engine, "Data Engineer", DATA_ENGINEER)
    both = threading.Barrier(2, timeout=10)
    began = itertools.count()

    def begin(*_: Any) -> None:
        if next(began) < 2:  # the two requests, not the Notion write after them
            both.wait()  # neither reads the application before both have begun

    served = cast(FastAPI, client.app).state.engine
    event.listen(served, "begin", begin)
    try:
        answers: list[int] = []
        threads = [
            threading.Thread(target=lambda: answers.append(_refuse(client, app_id)))
            for _ in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
    finally:
        event.remove(served, "begin", begin)

    assert sorted(answers) == [204, 409]
    assert _changes(engine, app_id) == [("sent", "refused", "candidate")]
    assert _state(engine, app_id) == "refused"


def test_notion_follows_the_refusal_and_its_undo_with_the_configured_status(
    data_dir: Path, engine: Engine, client: TestClient, notion: FakeNotion
):
    app_id = _sent_application(engine, "Data Engineer", DATA_ENGINEER)

    assert _refuse(client, app_id) == 204
    assert _status(notion) == "Refus"
    assert _undo(client, app_id) == 204
    assert _status(notion) == "Candidature envoyée"

    (data_dir / "notion.yaml").write_text(f"{NOTION_YAML}refused_status: Refusée\n")
    assert _refuse(client, app_id) == 204
    assert _status(notion) == "Refusée"
    assert "/v1/pages" not in [path for path, _, _ in notion.requests]

    # A refused row counts as applied, and a later send write keeps its status.
    assert "Refusée" in applied_statuses(data_dir)
    notion.rows = [_row(DATA_ENGINEER, "Data Engineer", "Brindille", "Refusée")]  # as Notion reads
    record_sent(data_dir, "Data Engineer", "Brindille", DATA_ENGINEER, base_url=notion.url)
    assert _status(notion) == "Refusée"


def test_a_refusal_write_overlapped_by_its_undo_leaves_notion_with_the_later_status(
    data_dir: Path, engine: Engine, client: TestClient, notion: FakeNotion
):
    app_id = _sent_application(engine, "Data Engineer", DATA_ENGINEER)
    assert _refuse(client, app_id) == 204
    held, release = threading.Event(), threading.Event()

    def hold() -> None:  # the first query waits: the refusal's write has read refused already
        if not held.is_set():
            held.set()
            release.wait(10)

    notion.on_query = hold
    refusal = threading.Thread(target=write_refusal_in_background, args=(engine, data_dir, app_id))
    refusal.start()
    assert held.wait(10)
    undo = threading.Thread(target=lambda: _undo(client, app_id))
    undo.start()
    for _ in range(100):  # the undo is committed, its own write about to start
        if _state(engine, app_id) == "sent":
            break
        time.sleep(0.05)
    release.set()
    refusal.join(10)
    undo.join(10)

    assert _state(engine, app_id) == "sent" and _status(notion) == "Candidature envoyée"


def test_without_a_matching_notion_row_a_refusal_creates_none(
    data_dir: Path, engine: Engine, client: TestClient, notion: FakeNotion
):
    notion.rows = []
    app_id = _sent_application(engine, "Data Engineer", DATA_ENGINEER)

    assert _refuse(client, app_id) == 204

    assert notion.methods == ["POST"]  # the query: no page written nor created
    assert last_write_status(data_dir).last_error is None


@pytest.mark.parametrize("failure", ["500", "timeout"])
def test_a_failed_notion_write_keeps_it_refused_shows_and_a_retry_writes_once(
    data_dir: Path, engine: Engine, client: TestClient, notion: FakeNotion,
    monkeypatch: pytest.MonkeyPatch, failure: str,
):  # fmt: skip
    app_id = _sent_application(engine, "Data Engineer", DATA_ENGINEER)
    if failure == "500":
        notion.write_answer = (500, {"object": "error", "message": "upstream-secret"})
    else:
        monkeypatch.setattr("applai.watch.notion.TIMEOUT_SECONDS", 0.2)
        notion.on_query = lambda: time.sleep(1)

    assert _refuse(client, app_id) == 204

    assert _state(engine, app_id) == "refused"
    services = client.get("/api/services").json()["applai"]
    row = next(r for r in services if r["id"] == "notion")
    assert row["state"] == "red" and row["last_error_at"]
    assert ("500" if failure == "500" else "cannot be reached") in row["last_error"]
    assert "upstream-secret" not in row["last_error"]
    assert _status(notion) == "Candidature envoyée"

    notion.write_answer, notion.on_query = None, lambda: None
    time.sleep(1)  # the slow query's handler has answered by now
    notion.methods.clear()
    assert _refuse(client, app_id) == 409  # already refused: nothing moves, nothing is written
    assert notion.methods == []
    assert _undo(client, app_id) == 204
    assert notion.methods == ["POST", "PATCH"]  # one query, one write: no page created
    assert _status(notion) == "Candidature envoyée"
    assert _refuse(client, app_id) == 204
    assert notion.methods == ["POST", "PATCH"] * 2 and _status(notion) == "Refus"
    assert last_write_status(data_dir).last_error is None
