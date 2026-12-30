"""The interview rounds of a sent application (#1505): facts the candidate writes, and the board's
process computed from them."""

import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from alembic import command
from fake_microsoft import FakeMicrosoft
from fake_microsoft import microsoft as microsoft  # fixture
from fake_notion import DATA_ENGINEER, NOTION_YAML, TOKEN, FakeNotion, notion_row
from fake_notion import notion as notion  # fixture
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import alembic_config
from reply_mails import (
    REFUSAL,
    agent_answer,
    application_of,
    board_row,
    changes_after_send,
    read_the_replies,
    reply_mail,
    sent_application,
)
from sqlalchemy import Engine, event

from applai.agents import FakeBackend
from applai.app import create_app

NOW = datetime(2026, 12, 29, 9, 30, tzinfo=UTC)
AT, STORED = "2026-12-29T09:30:00Z", NOW.replace(tzinfo=None)
HOUR = timedelta(hours=1)
UNKNOWN = 999_999
# No agent runs here, and no debrief is written.
NO_SHEET = {"prep_sheet": None, "prep_error": None, "preparing": False, "debrief": None}


class Clock:
    now = NOW

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def client(data_dir: Path, engine: Engine, clock: Clock):
    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend", clock=clock)
    with TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False) as client:
        yield client


@pytest.fixture
def app_id(engine: Engine, client: TestClient) -> int:
    return sent_application(engine, "Brindille", "Data Engineer")


def _at(moment: datetime | None) -> str | None:
    return moment and f"{moment:%Y-%m-%dT%H:%M:%SZ}"


def _round(
    start: datetime | None = None, end: datetime | None = None, **values: Any
) -> dict[str, Any]:
    empty = {"kind": "team", "person": None, "link": None, "status": "planned"}
    return {**empty, "starts_at": _at(start), "ends_at": _at(end), **values}


def _add(client: TestClient, app_id: int, body: dict[str, Any] | None = None) -> int:
    url = f"/api/applications/{app_id}/rounds"
    return client.post(url, json=body or _round()).status_code


def _rounds(client: TestClient, app_id: int) -> list[dict[str, Any]]:
    answer = client.get(f"/api/applications/{app_id}/rounds")
    assert answer.status_code == 200
    return answer.json()


def _change(client: TestClient, app_id: int, id: int, body: dict[str, Any]) -> int:
    return client.put(f"/api/applications/{app_id}/rounds/{id}", json=body).status_code


def _delete(client: TestClient, app_id: int, id: int) -> int:
    return client.delete(f"/api/applications/{app_id}/rounds/{id}").status_code


def _stands(client: TestClient, app_id: int) -> tuple[str | None, int | None, int]:
    _, row = board_row(client, app_id)
    return row["process"], row["round_position"], row["round_count"]


def test_an_interview_recorded_before_the_migration_keeps_its_group_with_no_process(
    data_dir: Path, engine: Engine
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0082")
    with closing(sqlite3.connect(data_dir / "applai.db")) as old, old:
        old.execute("UPDATE applications SET interview_at = '2026-12-16 09:30:00.000000'")

    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        group, row = board_row(client, app_id)
        assert (group, row["interview_at"]) == ("interviews", "2026-12-16T09:30:00Z")
        assert (_stands(client, app_id), _rounds(client, app_id)) == ((None, None, 0), [])
        assert client.delete(f"/api/applications/{app_id}/interview").status_code == 204


def test_rounds_are_added_last_listed_changed_and_deleted(client: TestClient, app_id: int):
    paris = _round(kind="first_call", person=" Alix Exemple ", link="https://meet.example.org/a")
    paris |= {"starts_at": "2027-01-05T10:00:00+01:00", "ends_at": "2027-01-05T10:45:00+01:00"}
    assert _add(client, app_id, paris) == 204
    assert _add(client, app_id, _round(kind="exercise")) == 204

    first, second = _rounds(client, app_id)
    assert first == {
        "id": first["id"],
        "position": 1,
        "kind": "first_call",
        "person": "Alix Exemple",
        "starts_at": "2027-01-05T09:00:00Z",
        "ends_at": "2027-01-05T09:45:00Z",
        "link": "https://meet.example.org/a",
        "status": "planned",
        **NO_SHEET,
    }
    assert second == {"id": second["id"], "position": 2, **_round(kind="exercise"), **NO_SHEET}

    # A change replaces every value of the round it names, and of no other.
    changed = _round(NOW, kind="final", status="done")
    kept = changed | NO_SHEET
    assert _change(client, app_id, second["id"], changed) == 204
    assert _rounds(client, app_id) == [first, {"id": second["id"], "position": 2, **kept}]

    assert _delete(client, app_id, first["id"]) == 204
    assert _rounds(client, app_id) == [{"id": second["id"], "position": 1, **kept}]


def test_the_id_of_a_deleted_round_is_never_the_next_ones(client: TestClient, app_id: int):
    assert _add(client, app_id) == 204
    [deleted] = _rounds(client, app_id)
    assert _delete(client, app_id, deleted["id"]) == 204
    assert _add(client, app_id, _round(person="Alix Exemple")) == 204

    # A page still showing the deleted round changes nothing.
    assert _change(client, app_id, deleted["id"], _round(status="done")) == 404
    assert _delete(client, app_id, deleted["id"]) == 404
    assert [r["person"] for r in _rounds(client, app_id)] == ["Alix Exemple"]


def test_an_unknown_application_or_round_is_a_404(engine: Engine, client: TestClient, app_id: int):
    assert _add(client, app_id) == 204
    [round] = _rounds(client, app_id)
    other = sent_application(engine, "Pivoine Analytics", "Data Engineer")

    assert client.get(f"/api/applications/{UNKNOWN}/rounds").status_code == 404
    assert _add(client, UNKNOWN) == 404
    for application, id in [(UNKNOWN, round["id"]), (app_id, UNKNOWN), (other, round["id"])]:
        assert _change(client, application, id, _round(status="done")) == 404
        assert _delete(client, application, id) == 404
    assert _rounds(client, app_id) == [round]


@pytest.mark.parametrize("state", ["validated", "refused", "dropped"])
def test_a_round_of_an_application_that_is_not_sent_is_a_409_that_changes_nothing(
    engine: Engine, client: TestClient, state: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer", state=state)

    assert _add(client, app_id) == 409
    assert (_change(client, app_id, 1, _round()), _delete(client, app_id, 1)) == (409, 409)

    assert _rounds(client, app_id) == []
    assert application_of(engine, app_id).interview_at is None


@pytest.mark.parametrize(
    "wrong",
    [
        {"starts_at": _at(NOW), "ends_at": _at(NOW - HOUR)},
        # 10:00 in Paris is 09:00 UTC, before 09:30 UTC.
        {"starts_at": _at(NOW), "ends_at": "2026-12-29T10:00:00+01:00"},
        {"starts_at": "2026-12-29T09:30:00"},  # in no time zone: which UTC time is it?
        {"starts_at": "0001-01-01T00:00:00+01:00"},  # before year 1 in UTC
        {"ends_at": "9999-12-31T23:30:00-05:00"},  # after year 9999 in UTC
        {"link": "javascript:alert(1)"},
        {"link": "ftp://example.org/a"},
        {"link": "https://"},
        {"link": "meet.example.org/a"},
        {"kind": "offer"},
        {"status": "to_record"},
    ],
    ids=str,
)
def test_a_wrong_value_is_a_422_that_changes_nothing(
    engine: Engine, client: TestClient, app_id: int, wrong: dict[str, Any]
):
    assert _add(client, app_id, _round() | wrong) == 422
    assert application_of(engine, app_id).interview_at is None

    assert _add(client, app_id) == 204
    [round] = _rounds(client, app_id)
    assert _change(client, app_id, round["id"], _round() | wrong) == 422
    assert _rounds(client, app_id) == [round]


def test_a_change_that_leaves_a_value_out_is_a_422_and_never_clears_it(
    client: TestClient, app_id: int
):
    assert _add(client, app_id, _round(status="done")) == 204
    [round] = _rounds(client, app_id)

    for key in _round():
        partial = {k: v for k, v in _round().items() if k != key}
        assert _change(client, app_id, round["id"], partial) == 422

    assert _rounds(client, app_id) == [round]


def test_the_first_round_records_the_interview_and_no_state_moves(
    engine: Engine, client: TestClient, clock: Clock, app_id: int
):
    assert _add(client, app_id, _round(NOW + 48 * HOUR)) == 204
    clock.now = NOW + HOUR
    assert _add(client, app_id) == 204

    group, row = board_row(client, app_id)
    assert (group, row["interview_at"]) == ("interviews", AT)  # the first add's, kept by the next
    assert changes_after_send(engine, app_id) == []


@pytest.mark.parametrize("failing", [False, True], ids=["Notion answers", "Notion fails"])
def test_notion_follows_the_round_that_records_the_interview_and_no_other(
    data_dir: Path,
    client: TestClient,
    app_id: int,
    notion: FakeNotion,
    monkeypatch: pytest.MonkeyPatch,
    failing: bool,
):
    monkeypatch.setattr("applai.notion.client.NOTION_API", notion.url)
    monkeypatch.setenv("APPLAI_NOTION_TOKEN", TOKEN)
    (data_dir / "notion.yaml").write_text(NOTION_YAML + "interview_status: Entretien\n")
    notion.rows = [notion_row(DATA_ENGINEER, "Data Engineer", "Brindille", "Candidature envoyée")]
    if failing:
        notion.write_answer = (500, {"object": "error"})

    assert _add(client, app_id) == 204

    status = notion.rows[0]["properties"]["Statut"]["status"]["name"]
    assert status == ("Candidature envoyée" if failing else "Entretien")
    services = client.get("/api/services").json()["applai"]
    error = next(r for r in services if r["id"] == "notion")["last_error"]
    assert ("500" in error) if failing else (error is None)
    assert len(_rounds(client, app_id)) == 1 and board_row(client, app_id)[0] == "interviews"

    notion.methods.clear()
    assert _add(client, app_id) == 204
    assert notion.methods == []


def test_the_interview_undo_is_a_409_while_the_application_has_a_round(
    client: TestClient, app_id: int
):
    undo = f"/api/applications/{app_id}/interview"
    assert _add(client, app_id, _round(status="cancelled")) == 204
    [round] = _rounds(client, app_id)

    assert client.delete(undo).status_code == 409
    assert board_row(client, app_id)[1]["interview_at"] == AT
    assert _rounds(client, app_id) == [round]

    assert _delete(client, app_id, round["id"]) == 204
    assert board_row(client, app_id)[1]["interview_at"] == AT  # only the undo clears it
    assert client.delete(undo).status_code == 204
    assert board_row(client, app_id)[0] == "sent"


DONE, CANCELLED = _round(status="done"), _round(status="cancelled")
TO_COME, UNDATED = _round(NOW + HOUR), _round()


@pytest.mark.parametrize(
    ("rounds", "stands"),
    [
        ([], (None, None, 0)),
        ([TO_COME], ("upcoming", 1, 1)),
        ([_round(NOW - 2 * HOUR, NOW + HOUR)], ("upcoming", 1, 1)),  # it is on now
        ([_round(NOW - HOUR / 2)], ("upcoming", 1, 1)),  # with no end, on for an hour
        ([_round(end=NOW + HOUR)], ("upcoming", 1, 1)),  # an exercise and its deadline
        ([UNDATED], ("to_schedule", 1, 1)),
        ([_round(NOW - 3 * HOUR, NOW - HOUR / 2)], ("to_record", 1, 1)),
        ([_round(NOW - HOUR)], ("to_record", 1, 1)),
        ([_round(end=NOW - HOUR)], ("to_record", 1, 1)),
        ([_round(datetime(9999, 12, 31, 23, 30))], ("upcoming", 1, 1)),  # no later time exists
        ([DONE, DONE], ("waiting", 2, 2)),
        ([DONE, CANCELLED], ("waiting", 1, 1)),
        ([CANCELLED], ("waiting", None, 0)),
        # The first planned one by position, whatever its date and those after it.
        ([DONE, UNDATED, TO_COME], ("to_schedule", 2, 3)),
        ([CANCELLED, DONE, CANCELLED, TO_COME, DONE], ("upcoming", 2, 3)),
    ],
    ids=str,
)
def test_the_board_says_where_the_process_stands(
    client: TestClient,
    app_id: int,
    rounds: list[dict[str, Any]],
    stands: tuple[str | None, int | None, int],
):
    for body in rounds:
        assert _add(client, app_id, body) == 204

    assert _stands(client, app_id) == stands
    assert board_row(client, app_id)[1]["rounds"] == _rounds(client, app_id)
    kept = [r["position"] for r in _rounds(client, app_id) if r["status"] != "cancelled"]
    assert kept == list(range(1, stands[2] + 1))


def test_a_round_whose_time_has_passed_stays_planned_until_the_candidate_says_so(
    client: TestClient, clock: Clock, app_id: int
):
    body = _round(NOW + HOUR)
    assert _add(client, app_id, body) == 204
    [round] = _rounds(client, app_id)

    clock.now = NOW + timedelta(days=30)
    assert _stands(client, app_id) == ("to_record", 1, 1)
    assert _rounds(client, app_id) == [round]

    assert _change(client, app_id, round["id"], body | {"status": "done"}) == 204
    assert _stands(client, app_id) == ("waiting", 1, 1)
    assert _change(client, app_id, round["id"], body) == 204  # undone: to record again
    assert _stands(client, app_id) == ("to_record", 1, 1)


@pytest.mark.parametrize("refusal", ["by hand", "mail"])
def test_a_refusal_keeps_the_rounds_and_its_undo_gives_the_process_back(
    data_dir: Path,
    engine: Engine,
    client: TestClient,
    app_id: int,
    microsoft: FakeMicrosoft,
    refusal: str,
):
    assert (_add(client, app_id, DONE), _add(client, app_id, TO_COME)) == (204, 204)
    rounds = _rounds(client, app_id)
    url = f"/api/applications/{app_id}/refusal"

    if refusal == "by hand":
        assert client.post(url).status_code == 204
    else:
        microsoft.mails.append(reply_mail(REFUSAL))
        backend = FakeBackend([agent_answer("refusal", [app_id])])
        assert read_the_replies(engine, data_dir, microsoft, backend) == []

    group, row = board_row(client, app_id)
    assert (group, row["rounds"]) == ("refused", rounds)
    assert (_stands(client, app_id), _rounds(client, app_id)) == ((None, 2, 2), rounds)
    assert _add(client, app_id) == 409
    assert _change(client, app_id, rounds[1]["id"], DONE) == 409
    assert _delete(client, app_id, rounds[1]["id"]) == 409

    assert client.delete(url).status_code == 204
    assert (_stands(client, app_id), _rounds(client, app_id)) == (("upcoming", 2, 2), rounds)


def _overlap(client: TestClient, *calls: Callable[[], int]) -> list[int]:
    """What the calls answer. Each, once it has read the rounds, waits for the others to read them
    too before it writes: they do unless the write lock keeps them out, and then it goes on."""
    all_read = threading.Barrier(len(calls), timeout=1)

    def read(_: Any, __: Any, statement: str, *___: Any) -> None:
        if statement.startswith("SELECT interview_rounds"):
            with suppress(threading.BrokenBarrierError):
                all_read.wait()

    answers: list[int] = []

    def answer(call: Callable[[], int]) -> None:
        answers.append(call())

    served = cast(FastAPI, client.app).state.engine
    event.listen(served, "after_cursor_execute", read)
    try:
        threads = [threading.Thread(target=answer, args=(call,)) for call in calls]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
    finally:
        event.remove(served, "after_cursor_execute", read)
    return answers


@pytest.mark.parametrize("recorded", [False, True], ids=["first rounds", "interview recorded"])
def test_two_overlapping_adds_keep_both_rounds_at_two_positions(
    client: TestClient, app_id: int, recorded: bool
):
    if recorded:
        assert client.post(f"/api/applications/{app_id}/interview").status_code == 204

    answers = _overlap(
        client,
        lambda: _add(client, app_id, _round(person="Alix Exemple")),
        lambda: _add(client, app_id, _round(person="Noa Exemple")),
    )

    assert answers == [204, 204]
    found = {(r["position"], r["person"]) for r in _rounds(client, app_id)}
    assert {position for position, _ in found} == {1, 2}
    assert {person for _, person in found} == {"Alix Exemple", "Noa Exemple"}


def test_two_overlapping_changes_of_a_round_never_mix_their_values(client: TestClient, app_id: int):
    assert _add(client, app_id) == 204
    [round] = _rounds(client, app_id)
    # Each changes a value the other leaves as it was: only a mix would hold both.
    one, two = _round(person="Alix Exemple"), _round(kind="final", status="done")

    answers = _overlap(
        client,
        lambda: _change(client, app_id, round["id"], one),
        lambda: _change(client, app_id, round["id"], two),
    )

    assert answers == [204, 204]
    [found] = _rounds(client, app_id)
    assert {k: v for k, v in found.items() if k in one} in (one, two)


def _patch(client: TestClient, app_id: int, id: int, changes: dict[str, Any]) -> int:
    return client.patch(f"/api/applications/{app_id}/rounds/{id}", json=changes).status_code


def test_two_overlapping_partial_changes_of_a_round_both_stand(client: TestClient, app_id: int):
    assert _add(client, app_id, _round(NOW + HOUR)) == 204
    [round] = _rounds(client, app_id)

    answers = _overlap(
        client,
        lambda: _patch(client, app_id, round["id"], {"person": "Alix Exemple"}),
        lambda: _patch(client, app_id, round["id"], {"status": "done"}),
    )

    assert answers == [204, 204]
    assert _rounds(client, app_id) == [round | {"person": "Alix Exemple", "status": "done"}]


@pytest.mark.parametrize(
    "wrong",
    [
        {"ends_at": _at(NOW - HOUR)},  # before the start the round already has
        {"link": "javascript:alert(1)"},
        {"status": None},
        {"position": 4},
    ],
    ids=str,
)
def test_a_wrong_partial_change_is_a_422_that_changes_nothing(
    client: TestClient, app_id: int, wrong: dict[str, Any]
):
    assert _add(client, app_id, _round(NOW)) == 204
    [round] = _rounds(client, app_id)

    assert _patch(client, app_id, round["id"], wrong) == 422
    assert _rounds(client, app_id) == [round]


def test_a_partial_change_of_a_round_gone_or_refused_changes_nothing(
    client: TestClient, app_id: int
):
    assert _add(client, app_id) == 204
    [round] = _rounds(client, app_id)

    assert _patch(client, app_id, UNKNOWN, {"status": "done"}) == 404
    assert client.post(f"/api/applications/{app_id}/refusal").status_code == 204
    assert _patch(client, app_id, round["id"], {"status": "done"}) == 409
    assert _rounds(client, app_id) == [round]
