"""An interview or an exchange, read in a mail or clicked, and its undo update the application's
Notion row (#1392), against a fake Notion, Graph and model, on a real database."""

import threading
import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path

import pytest
from fake_microsoft import FakeMicrosoft
from fake_microsoft import microsoft as microsoft  # fixture
from fake_notion import DATA_ENGINEER, NOTION_YAML, FakeNotion, notion_row
from fake_notion import data_dir as data_dir  # fixture
from fake_notion import notion as notion  # fixture
from fastapi.testclient import TestClient
from reply_mails import (
    PROPOSED,
    REFUSAL,
    agent_answer,
    application_of,
    board_row,
    later_mail,
    read_the_replies,
    reply_mail,
    sent_application,
)
from sqlalchemy import Engine

from applai.agents import FakeBackend
from applai.app import create_app
from applai.watch.notion import applied_statuses, last_write_status, record_sent

SENT, INTERVIEW, EXCHANGE = "Candidature envoyée", "Entretien", "Échange avec la société"
STATUS = {"interview": INTERVIEW, "exchange": EXCHANGE}
KEYS = {fact: f"{fact}_status: {status}\n" for fact, status in STATUS.items()}
EACH_FACT = pytest.mark.parametrize("fact", ["interview", "exchange"])

Record = Callable[[int, str], None]


@pytest.fixture
def client(
    data_dir: Path, engine: Engine, notion: FakeNotion, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setattr("applai.notion.client.NOTION_API", notion.url)
    _configure(data_dir, "interview", "exchange")
    _row_at(notion, SENT)
    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


@pytest.fixture
def by_mail(data_dir: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient) -> Record:
    """Record a fact or a refusal on an application from a new mail, which the watch reads."""

    def read(app_id: int, kind: str) -> None:
        count, text = len(microsoft.mails), REFUSAL if kind == "refusal" else PROPOSED
        microsoft.mails.append(later_mail(text, f"reply-{count}", minutes=count))
        backend = FakeBackend([agent_answer(kind, [app_id])])
        assert read_the_replies(engine, data_dir, microsoft, backend) == []

    return read


@pytest.fixture(params=["mail", "button"])
def record(request: pytest.FixtureRequest, by_mail: Record, client: TestClient) -> Record:
    """by_mail, or a click on the button."""
    return by_mail if request.param == "mail" else partial(_click, client)


def _click(client: TestClient, app_id: int, button: str) -> None:
    assert client.post(f"/api/applications/{app_id}/{button}").status_code == 204


def _configure(data_dir: Path, *facts: str) -> None:
    (data_dir / "notion.yaml").write_text(NOTION_YAML + "".join(KEYS[fact] for fact in facts))


def _row_at(notion: FakeNotion, status: str | None) -> None:
    notion.rows = [notion_row(DATA_ENGINEER, "Data Engineer", "Brindille", status)]


def _application(engine: Engine, state: str = "sent") -> int:
    return sent_application(engine, "Brindille", "Data Engineer", state=state)


def _undo(client: TestClient, app_id: int, fact: str) -> None:
    assert client.delete(f"/api/applications/{app_id}/{fact}").status_code == 204


def _status(notion: FakeNotion) -> str | None:
    value = notion.rows[0]["properties"]["Statut"]["status"]
    return value and value["name"]


def _recorded(engine: Engine, app_id: int, fact: str) -> bool:
    return getattr(application_of(engine, app_id), f"{fact}_at") is not None


def _notion_service(client: TestClient) -> tuple[str, str | None]:
    services = client.get("/api/services").json()["applai"]
    row = next(r for r in services if r["id"] == "notion")
    return row["state"], row["last_error"]


def test_the_row_takes_the_furthest_fact_and_each_undo_writes_what_is_true_then(
    engine: Engine, client: TestClient, notion: FakeNotion, record: Record
):
    app_id = _application(engine)

    record(app_id, "interview")
    assert _status(notion) == INTERVIEW
    record(app_id, "exchange")
    assert _status(notion) == INTERVIEW  # the furthest it got

    _undo(client, app_id, "interview")
    assert _status(notion) == EXCHANGE
    record(app_id, "interview")
    _undo(client, app_id, "exchange")
    assert _status(notion) == INTERVIEW
    _undo(client, app_id, "interview")
    assert _status(notion) == SENT

    record(app_id, "exchange")
    assert _status(notion) == EXCHANGE
    _undo(client, app_id, "exchange")
    assert _status(notion) == SENT
    assert len(notion.rows) == 1


@EACH_FACT
@pytest.mark.parametrize("status", ["Offre reçue", "Archivée", "Refus", None])
def test_a_row_at_another_status_keeps_it_for_a_fact_and_its_undo(
    engine: Engine,
    client: TestClient,
    notion: FakeNotion,
    record: Record,
    fact: str,
    status: str | None,
):
    app_id = _application(engine)
    _row_at(notion, status)

    record(app_id, fact)
    assert _status(notion) == status and _recorded(engine, app_id, fact)
    _undo(client, app_id, fact)

    assert _status(notion) == status and "PATCH" not in notion.methods


@EACH_FACT
@pytest.mark.parametrize("without", ["its key", "any key", "notion.yaml", "a token", "a row"])
def test_without_a_key_a_config_or_a_row_nothing_is_written_and_the_fact_is_recorded(
    data_dir: Path,
    engine: Engine,
    client: TestClient,
    notion: FakeNotion,
    record: Record,
    monkeypatch: pytest.MonkeyPatch,
    without: str,
    fact: str,
):
    app_id = _application(engine)
    other = "exchange" if fact == "interview" else "interview"
    _row_at(notion, STATUS[other])  # set by hand: a key of its own must not touch it either
    if without == "its key":
        _configure(data_dir, other)
    elif without == "any key":
        _configure(data_dir)
    elif without == "notion.yaml":
        (data_dir / "notion.yaml").unlink()
    elif without == "a token":
        monkeypatch.delenv("APPLAI_NOTION_TOKEN")
    else:
        notion.rows = []

    record(app_id, fact)

    assert _recorded(engine, app_id, fact)
    assert board_row(client, app_id)[0] == f"{fact}s"
    _undo(client, app_id, fact)
    assert "PATCH" not in notion.methods
    assert "/v1/pages" not in [path for path, _, _ in notion.requests]
    assert last_write_status(data_dir).last_error is None


def test_a_fact_without_its_key_is_passed_over_by_the_next_one_that_has_it(
    data_dir: Path, engine: Engine, client: TestClient, notion: FakeNotion, record: Record
):
    app_id = _application(engine)
    _configure(data_dir, "exchange")
    record(app_id, "interview")
    assert _status(notion) == SENT

    record(app_id, "exchange")
    assert _status(notion) == EXCHANGE

    # A refusal and its undo write as before, the interview having no status of its own.
    _click(client, app_id, "refusal")
    assert _status(notion) == "Refus"
    _undo(client, app_id, "refusal")
    assert _status(notion) == EXCHANGE


@pytest.mark.parametrize("code", [400, 500], ids=["unknown status", "5xx"])
def test_a_failed_write_keeps_the_fact_shows_and_the_next_change_writes_the_right_status(
    data_dir: Path,
    engine: Engine,
    client: TestClient,
    notion: FakeNotion,
    record: Record,
    code: int,
):
    app_id = _application(engine)
    notion.write_answer = (code, {"object": "error", "message": "upstream-secret"})

    record(app_id, "exchange")

    assert _recorded(engine, app_id, "exchange") and _status(notion) == SENT
    state, error = _notion_service(client)
    assert state == "red" and error is not None and str(code) in error
    assert "upstream-secret" not in error

    _undo(client, app_id, "exchange")  # its write fails too
    assert not _recorded(engine, app_id, "exchange") and _notion_service(client)[0] == "red"

    notion.write_answer = None
    notion.methods.clear()
    record(app_id, "interview")
    assert _status(notion) == INTERVIEW and notion.methods == ["POST", "PATCH"]
    assert last_write_status(data_dir).last_error is None


@pytest.mark.parametrize(
    ("later", "status"), [("undo", SENT), ("refusal", "Refus"), ("exchange undo", INTERVIEW)]
)
def test_an_interview_overlapped_by_a_later_change_leaves_the_status_of_the_later_one(
    engine: Engine, client: TestClient, notion: FakeNotion, later: str, status: str
):
    app_id = _application(engine)
    if later == "exchange undo":
        _click(client, app_id, "exchange")
    held, release = _hold_the_first_query(notion)
    url = f"/api/applications/{app_id}"

    interview = threading.Thread(target=client.post, args=(f"{url}/interview",))
    interview.start()
    assert held.wait(10)
    second = {
        "undo": lambda: client.delete(f"{url}/interview"),
        "refusal": lambda: client.post(f"{url}/refusal"),
        "exchange undo": lambda: client.delete(f"{url}/exchange"),
    }[later]
    change = threading.Thread(target=second)
    change.start()
    _wait_until(
        lambda: {
            "undo": not _recorded(engine, app_id, "interview"),
            "refusal": application_of(engine, app_id).state == "refused",
            "exchange undo": not _recorded(engine, app_id, "exchange"),
        }[later]
    )
    release.set()
    interview.join(10)
    change.join(10)

    assert _status(notion) == status


def _hold_the_first_query(notion: FakeNotion) -> tuple[threading.Event, threading.Event]:
    held, release = threading.Event(), threading.Event()

    def hold() -> None:  # the first write has read the application already, and waits here
        if not held.is_set():
            held.set()
            release.wait(10)

    notion.on_query = hold
    return held, release


def _wait_until(true: Callable[[], bool]) -> None:
    for _ in range(200):
        if true():
            return
        time.sleep(0.05)
    raise AssertionError("the later change was not recorded")


@EACH_FACT
def test_a_refusal_after_a_fact_writes_refused_and_its_undo_writes_the_fact_back(
    engine: Engine, client: TestClient, notion: FakeNotion, record: Record, fact: str
):
    app_id = _application(engine)
    _click(client, app_id, fact)

    record(app_id, "refusal")

    assert _status(notion) == "Refus"
    _undo(client, app_id, "refusal")
    assert _status(notion) == STATUS[fact]


def test_after_a_failed_undo_of_a_refusal_a_fact_leaves_the_row_and_the_error_stays_shown(
    engine: Engine, client: TestClient, notion: FakeNotion
):
    app_id = _application(engine)
    _click(client, app_id, "refusal")
    notion.write_answer = (500, {"object": "error"})
    _undo(client, app_id, "refusal")
    notion.write_answer = None

    _click(client, app_id, "interview")

    # « Refus » may be the candidate's own by now: only a refusal and its undo write over it.
    assert _status(notion) == "Refus" and _notion_service(client)[0] == "red"


@pytest.mark.parametrize("change", ["interview", "exchange", "refusal"])
def test_without_a_row_the_error_of_the_failed_send_write_stays_shown(
    engine: Engine, client: TestClient, notion: FakeNotion, change: str
):
    app_id = _application(engine, state="validated")
    notion.rows = []
    notion.write_answer = (500, {"object": "error"})
    _click(client, app_id, "sent")
    notion.write_answer = None

    _click(client, app_id, change)

    assert "PATCH" not in notion.methods and _notion_service(client)[0] == "red"


def test_a_send_moves_a_row_at_exchange_to_the_interview_recorded_before_it(
    engine: Engine, client: TestClient, notion: FakeNotion, by_mail: Record
):
    app_id = _application(engine, state="validated")
    _row_at(notion, EXCHANGE)
    by_mail(app_id, "interview")

    _click(client, app_id, "sent")

    assert _status(notion) == INTERVIEW


@EACH_FACT
@pytest.mark.parametrize("row", ["to do", "none"])
def test_a_fact_read_before_the_application_was_marked_sent_reaches_the_row_with_the_send(
    engine: Engine, client: TestClient, notion: FakeNotion, by_mail: Record, fact: str, row: str
):
    app_id = _application(engine, state="validated")
    _row_at(notion, "À préparer")
    if row == "none":
        notion.rows = []
    by_mail(app_id, fact)
    assert _recorded(engine, app_id, fact) and notion.methods == []  # not sent: no status yet

    _click(client, app_id, "sent")

    assert len(notion.rows) == 1 and _status(notion) == STATUS[fact]


def test_a_mail_read_again_once_the_application_is_sent_updates_the_row(
    data_dir: Path,
    engine: Engine,
    client: TestClient,
    microsoft: FakeMicrosoft,
    notion: FakeNotion,
):
    microsoft.mails.append(reply_mail(PROPOSED))
    assert read_the_replies(engine, data_dir, microsoft, FakeBackend([])) == []
    app_id = _application(engine, state="validated")
    _click(client, app_id, "sent")
    assert _status(notion) == SENT
    backend = FakeBackend([agent_answer("interview", [app_id])])

    assert read_the_replies(engine, data_dir, microsoft, backend) == []

    assert _status(notion) == INTERVIEW


def test_an_interview_clicked_while_the_send_is_written_leaves_interview_on_the_new_row(
    engine: Engine, client: TestClient, notion: FakeNotion
):
    app_id = _application(engine, state="validated")
    notion.rows.clear()
    held, release = _hold_the_first_query(notion)
    url = f"/api/applications/{app_id}"

    send = threading.Thread(target=client.post, args=(f"{url}/sent",))
    send.start()
    assert held.wait(10)
    interview = threading.Thread(target=client.post, args=(f"{url}/interview",))
    interview.start()
    _wait_until(lambda: _recorded(engine, app_id, "interview"))
    release.set()
    send.join(10)
    interview.join(10)

    assert len(notion.rows) == 1 and _status(notion) == INTERVIEW


@EACH_FACT
def test_a_row_at_a_facts_status_counts_as_applied_and_a_later_send_write_keeps_it(
    data_dir: Path, client: TestClient, notion: FakeNotion, fact: str
):
    assert STATUS[fact] in applied_statuses(data_dir)
    _row_at(notion, STATUS[fact])

    record_sent(data_dir, "Data Engineer", "Brindille", DATA_ENGINEER, base_url=notion.url)

    assert _status(notion) == STATUS[fact]
    _configure(data_dir)
    assert applied_statuses(data_dir) == (SENT, "Refus")
