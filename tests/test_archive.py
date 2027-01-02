"""The candidate archives a sent application (#1603): the routes, the board and Notion."""

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from code_filling import overlapping_calls
from fake_microsoft import FakeMicrosoft
from fake_microsoft import microsoft as microsoft  # fixture
from fake_notion import DATA_ENGINEER, NOTION_YAML, FakeNotion, notion_row, sent_notion_application
from fake_notion import data_dir as data_dir  # fixture
from fake_notion import notion as notion  # fixture
from fastapi.testclient import TestClient
from reply_mails import (
    REFUSAL,
    agent_answer,
    board_row,
    changes_after_send,
    read_the_replies,
    reply_mail,
    sent_application,
)
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import FakeBackend
from applai.app import create_app
from applai.models import Application, Label
from applai.watch.notion import last_write_status

BODY = {"reasons": ["no_news", "salary"], "note": "Plus de réponse depuis la visio."}
ARCHIVED_YAML = (
    f"{NOTION_YAML}interview_status: Entretien\narchived_statuses: [Abandonnée, Sans suite]\n"
)
NOON = datetime(2026, 12, 18, 12)


@pytest.fixture
def client(
    data_dir: Path, engine: Engine, notion: FakeNotion, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setattr("applai.notion.client.NOTION_API", notion.url)
    notion.rows = [notion_row(DATA_ENGINEER, "Data Engineer", "Brindille", "Candidature envoyée")]
    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _url(app_id: int, end: str = "archive") -> str:
    return f"/api/applications/{app_id}/{end}"


def _archive(client: TestClient, app_id: int, body: dict[str, Any] = BODY) -> int:
    return client.post(_url(app_id), json=body).status_code


def _stored(engine: Engine, app_id: int) -> tuple[bool, list[tuple[str, list[str], str | None]]]:
    """Whether the date is set, and the archive labels."""
    with Session(engine) as session:
        labels = session.scalars(
            select(Label).where(Label.application_id == app_id, Label.decision == "archived")
        )
        found = [(x.level, x.reasons, x.note) for x in labels if not x.correction]
        return session.get_one(Application, app_id).archived_at is not None, found


def _groups(client: TestClient, app_id: int) -> list[str]:
    board = client.get("/api/applications").json()
    return [group for group, rows in board.items() if any(r["id"] == app_id for r in rows)]


def _set(engine: Engine, app_id: int, **values: Any) -> None:
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, app_id)
        for name, value in values.items():
            setattr(application, name, value)


@pytest.mark.parametrize(
    ("facts", "left"),
    [({}, "sent"), ({"interview_at": NOON}, "interviews"), ({"exchange_at": NOON}, "exchanges")],
)
def test_archive_moves_no_state_serves_it_in_archived_only_and_the_undo_puts_it_back(
    engine: Engine, client: TestClient, facts: dict[str, Any], left: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    _set(engine, app_id, **facts)

    assert _archive(client, app_id) == 204

    group, row = board_row(client, app_id)
    assert (_groups(client, app_id), row["state"]) == (["archived"], "sent")
    assert row["archived_at"] and row["reasons"] == BODY["reasons"] and row["note"] == BODY["note"]
    assert changes_after_send(engine, app_id) == []
    assert client.delete(_url(app_id)).status_code == 204
    assert _groups(client, app_id) == [left]
    row = board_row(client, app_id)[1]
    assert (row["archived_at"], row["reasons"], row["note"]) == (None, [], None)

    assert _archive(client, app_id, {"reasons": []}) == 204  # the latest label is the one shown
    row = board_row(client, app_id)[1]
    assert (group, row["reasons"], row["note"]) == ("archived", [], None)
    assert _stored(engine, app_id)[0]


@pytest.mark.parametrize("state", ["validated", "refused", "dropped"])
def test_only_a_sent_application_is_archived_once_with_known_reasons(
    engine: Engine, client: TestClient, state: str
):
    other = sent_application(engine, "Brindille", "Analyste", state=state)
    assert (_archive(client, other), client.delete(_url(other)).status_code) == (409, 409)
    assert _stored(engine, other) == (False, [])
    assert _archive(client, 999_999) == 404

    app_id = sent_application(engine, "Brindille", "Data Engineer")
    assert client.delete(_url(app_id)).status_code == 409  # nothing archived
    assert _archive(client, app_id, {"reasons": ["experience"]}) == 422
    assert _archive(client, app_id, {"reasons": [], "note": "x" * 2001}) == 422
    assert _stored(engine, app_id) == (False, [])
    assert _archive(client, app_id) == 204
    assert _archive(client, app_id, {"reasons": ["company"]}) == 409
    assert _stored(engine, app_id) == (True, [("application", BODY["reasons"], BODY["note"])])


def test_two_overlapping_archives_leave_one_date_and_one_label(engine: Engine, client: TestClient):
    app_id = sent_application(engine, "Brindille", "Data Engineer")

    call = lambda: _archive(client, app_id)  # noqa: E731
    assert sorted(overlapping_calls(client, call, call)) == [204, 409]

    assert _stored(engine, app_id) == (True, [("application", BODY["reasons"], BODY["note"])])


@pytest.mark.parametrize("how", ["by hand", "by a mail"])
def test_archived_then_refused_and_undone_it_is_archived_again_with_its_reasons(
    tmp_path: Path, engine: Engine, client: TestClient, microsoft: FakeMicrosoft, how: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    assert _archive(client, app_id) == 204

    if how == "by hand":
        assert client.post(_url(app_id, "refusal")).status_code == 204
    else:
        microsoft.mails.append(reply_mail(REFUSAL))
        backend = FakeBackend([agent_answer("refusal", [app_id])])
        assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert _groups(client, app_id) == ["refused"]
    assert client.delete(_url(app_id, "refusal")).status_code == 204
    assert _groups(client, app_id) == ["archived"]
    assert board_row(client, app_id)[1]["reasons"] == BODY["reasons"]
    # The archive's label is no gate of the trace, not even of the undo's move back to sent.
    steps = client.get(_url(app_id, "trace")).json()["steps"]
    assert "archived" not in [step.get("decision") for step in steps]


def test_an_archived_application_records_no_interview_exchange_or_round(
    engine: Engine, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    empty = {"starts_at": None, "ends_at": None, "person": None, "link": None}
    round = {"kind": "team", "status": "planned", **empty}
    assert client.post(_url(app_id, "rounds"), json=round).status_code == 204
    [before] = client.get(_url(app_id, "rounds")).json()
    assert _archive(client, app_id) == 204
    one = f"rounds/{before['id']}"

    refused = [
        client.post(_url(app_id, "interview")),
        client.delete(_url(app_id, "interview")),
        client.post(_url(app_id, "exchange")),
        client.delete(_url(app_id, "exchange")),
        client.post(_url(app_id, "rounds"), json=round),
        client.put(_url(app_id, one), json=round | {"status": "done"}),
        client.patch(_url(app_id, one), json={"status": "done"}),
        client.delete(_url(app_id, one)),
        client.post(
            _url(app_id, f"{one}/training/questions"), json={"text": "Pourquoi ?", "language": "fr"}
        ),
    ]

    assert [(r.status_code, r.json()["detail"]) for r in refused] == [
        (409, "application_archived")
    ] * len(refused)
    assert client.get(_url(app_id, "rounds")).json() == [before]
    row = board_row(client, app_id)[1]
    assert (row["process"], row["exchange_at"]) == (None, None)
    # Its debrief is saved, as a refused one's, with no next step.
    debrief: dict[str, Any] = {"version": 0, "questions": [], "was_hard": "", "next": None}
    debrief["went_well"] = "Clair."
    url = _url(app_id, f"{one}/debrief")
    assert client.put(url, json=debrief).status_code == 200
    following = debrief | {"version": 1, "next": {"step": "round", "pick": "new"}}
    answer = client.put(url, json=following)
    assert (answer.status_code, answer.json()["detail"]) == (409, "debrief_archived")
    assert len(client.get(_url(app_id, "rounds")).json()) == 1


def _status(notion: FakeNotion) -> str:
    return notion.rows[0]["properties"]["Statut"]["status"]["name"]


@pytest.mark.parametrize(
    ("facts", "back"),
    [({}, "Candidature envoyée"), ({"interview_at": NOON}, "Entretien")],
)
def test_notion_takes_the_first_archived_status_and_the_undo_writes_where_it_stands(
    data_dir: Path,
    engine: Engine,
    client: TestClient,
    notion: FakeNotion,
    facts: dict[str, Any],
    back: str,
):
    (data_dir / "notion.yaml").write_text(ARCHIVED_YAML)
    app_id = sent_notion_application(engine, "Data Engineer", DATA_ENGINEER)
    _set(engine, app_id, **facts)

    assert _archive(client, app_id) == 204
    assert _status(notion) == "Abandonnée"
    assert client.post(_url(app_id, "refusal")).status_code == 204  # a refusal goes before
    assert _status(notion) == "Refus"
    assert client.delete(_url(app_id, "refusal")).status_code == 204
    assert _status(notion) == "Abandonnée"
    assert client.delete(_url(app_id)).status_code == 204
    assert _status(notion) == back


def test_without_archived_statuses_no_request_writes(
    data_dir: Path, engine: Engine, client: TestClient, notion: FakeNotion
):
    app_id = sent_notion_application(engine, "Data Engineer", DATA_ENGINEER)

    assert _archive(client, app_id) == 204
    assert client.delete(_url(app_id)).status_code == 204

    assert notion.requests == []
    assert last_write_status(data_dir).last_error is None


def test_a_failed_notion_write_leaves_it_archived_shows_and_the_retry_writes_once(
    data_dir: Path, engine: Engine, client: TestClient, notion: FakeNotion
):
    (data_dir / "notion.yaml").write_text(ARCHIVED_YAML)
    app_id = sent_notion_application(engine, "Data Engineer", DATA_ENGINEER)
    notion.write_answer = (500, {"object": "error"})

    assert _archive(client, app_id) == 204

    assert _groups(client, app_id) == ["archived"]
    services = client.get("/api/services").json()["applai"]
    row = next(r for r in services if r["id"] == "notion")
    assert row["state"] == "red" and "500" in row["last_error"]
    notion.write_answer = None
    notion.methods.clear()
    assert _archive(client, app_id) == 409 and notion.methods == []
    assert client.delete(_url(app_id)).status_code == 204
    assert notion.methods == ["POST", "PATCH"] and _status(notion) == "Candidature envoyée"
