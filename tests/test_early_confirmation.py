"""A confirmation read before its application was marked sent is read again once it is (#896),
against a fake Graph and model, on a real database."""

import threading
import time
from datetime import timedelta
from pathlib import Path

import httpx2
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_acknowledgment_mail import (  # type: ignore[import-not-found]
    _ack,  # pyright: ignore[reportPrivateUsage]
)
from test_mail import NOW, FakeMicrosoft  # type: ignore[import-not-found]
from test_mail import engine as engine  # type: ignore[import-not-found]  # fixture
from test_mail import microsoft as microsoft  # type: ignore[import-not-found]  # fixture
from test_refusal_mail import (  # type: ignore[import-not-found]
    ACKNOWLEDGMENT,
    REFUSAL,
    _answer,  # pyright: ignore[reportPrivateUsage]
    _app,  # pyright: ignore[reportPrivateUsage]
    _mail,  # pyright: ignore[reportPrivateUsage]
    _mails_read,  # pyright: ignore[reportPrivateUsage]
    _read,  # pyright: ignore[reportPrivateUsage]
)
from test_updates_folder import (  # type: ignore[import-not-found]
    FOLDER,
    FOLDER_ID,
    _with_folder,  # pyright: ignore[reportPrivateUsage]
)

from applai.agents import AgentError, FailureKind, FakeBackend
from applai.models import Application, MailRead, Offer
from applai.orchestrator import Actor, move


def _validated(engine: Engine, company: str = "Brindille", title: str = "Data Engineer") -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/{company}/{title}", title=title,
                      company=company)  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state="validated")
        session.add(application)
        session.flush()
        return application.id


def _mark_sent(engine: Engine, app_id: int) -> None:
    with Session(engine) as session, session.begin():
        move(session, session.get_one(Application, app_id), "sent", Actor.CANDIDATE)


def _agent_read(engine: Engine) -> list[tuple[str, bool | None]]:
    with Session(engine) as session:
        return [(m.message_id, m.agent_read) for m in session.scalars(select(MailRead))]


def _unread_confirmation(
    tmp_path: Path,
    engine: Engine,
    microsoft: FakeMicrosoft,
    age: timedelta = timedelta(hours=1),
    text: str = ACKNOWLEDGMENT,
) -> int:
    """The watch reads a confirmation (or the text given) whose application is not marked sent
    yet, and has no agent run for it; then the application is validated and marked sent."""
    mail = _mail(text)
    mail.received = NOW - age
    microsoft.mails.append(mail)
    backend = FakeBackend([])
    assert _read(engine, tmp_path, microsoft, backend) == []
    assert backend.specs == [] and _agent_read(engine) == [("reply-1", False)]
    app_id = _validated(engine)
    _mark_sent(engine, app_id)
    return app_id


def test_a_confirmation_read_before_the_send_is_read_by_the_agent_at_the_next_run(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    _with_folder(tmp_path, microsoft)
    app_id = _unread_confirmation(tmp_path, engine, microsoft)
    stored = (NOW - timedelta(hours=1)).replace(tzinfo=None)
    backend = FakeBackend([_ack([app_id])])

    assert _read(engine, tmp_path, microsoft, backend) == []

    assert _app(engine, app_id).acknowledged_at == stored
    assert microsoft.moves == [("reply-1", FOLDER_ID)]
    assert len(backend.specs) == 1
    assert _agent_read(engine) == [("reply-1", True)]
    assert _mails_read(engine) == [("reply-1", "reply")]


def test_a_refusal_read_before_the_send_is_moved_to_the_folder_and_refuses_it_at_the_next_run(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    _with_folder(tmp_path, microsoft)
    app_id = _unread_confirmation(tmp_path, engine, microsoft, text=REFUSAL)
    backend = FakeBackend([_answer("refusal", [app_id])])

    assert _read(engine, tmp_path, microsoft, backend) == []

    assert microsoft.moves == [("reply-1", FOLDER_ID)]
    assert _app(engine, app_id).state == "refused"
    assert _agent_read(engine) == [("reply-1", True)]
    assert len(backend.specs) == 1


@pytest.mark.parametrize(("age", "read"), [(timedelta(days=2), True), (timedelta(days=4), False)])
def test_only_a_reply_received_at_most_3_days_before_the_send_is_read_again(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, age: timedelta, read: bool
):
    app_id = _unread_confirmation(tmp_path, engine, microsoft, age)
    backend = FakeBackend([_ack([app_id])])

    assert _read(engine, tmp_path, microsoft, backend) == []

    assert len(backend.specs) == int(read)
    assert (_app(engine, app_id).acknowledged_at is not None) == read
    assert _agent_read(engine) == [("reply-1", read)]


def test_a_reply_the_agent_read_is_not_read_again_nor_fetched_again(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = _unread_confirmation(tmp_path, engine, microsoft)
    backend = FakeBackend([_ack([app_id])])
    assert _read(engine, tmp_path, microsoft, backend) == []
    listings = len(microsoft.filters)

    assert _read(engine, tmp_path, microsoft, backend) == []

    assert len(backend.specs) == 1
    assert len(microsoft.filters) == listings + 1  # the new mail, nothing else


def test_a_reply_that_does_not_name_the_companys_application_is_checked_once_more_only(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    mail = _mail("Les soldes d'hiver commencent : -30 % sur tout le rayon.")
    microsoft.mails.append(mail)
    backend = FakeBackend([])
    assert _read(engine, tmp_path, microsoft, backend) == []
    _mark_sent(engine, _validated(engine))

    assert _read(engine, tmp_path, microsoft, backend) == []
    listings = len(microsoft.filters)
    assert _read(engine, tmp_path, microsoft, backend) == []

    assert backend.specs == [] and _agent_read(engine) == [("reply-1", False)]
    assert len(microsoft.filters) == listings + 1  # the new mail, nothing else


def test_the_rows_read_before_the_column_existed_count_as_read_by_the_agent(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    microsoft.mails.append(_mail(ACKNOWLEDGMENT))
    received = (NOW - timedelta(hours=1)).replace(tzinfo=None)
    with Session(engine) as session, session.begin():
        session.add(MailRead(user_id=1, message_id="reply-1", kind="reply", agent_read=None,
                             sender="talents@example.org", received_at=received))  # fmt: skip
    app_id = _validated(engine)
    _mark_sent(engine, app_id)
    backend = FakeBackend([_ack([app_id])])

    assert _read(engine, tmp_path, microsoft, backend) == []

    assert backend.specs == [] and _app(engine, app_id).acknowledged_at is None
    assert _agent_read(engine) == [("reply-1", None)]


@pytest.mark.parametrize("failure", ["agent", "move"])
def test_a_failed_agent_or_move_records_nothing_and_the_next_run_reads_the_reply_again_once(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, failure: str
):
    _with_folder(tmp_path, microsoft)
    app_id = _unread_confirmation(tmp_path, engine, microsoft)
    if failure == "agent":
        failed = AgentError("mail_reply", FailureKind.API_ERROR)
        backend = FakeBackend([failed, _ack([app_id])])
    else:
        backend = FakeBackend([_ack([app_id])] * 2)
        microsoft.move_failures.append(503)

    errors = _read(engine, tmp_path, microsoft, backend)

    assert len(errors) == 1 and errors[0].startswith("talents@example.org: ")
    assert _agent_read(engine) == [("reply-1", False)]
    assert _app(engine, app_id).acknowledged_at is None and microsoft.moves == []

    assert _read(engine, tmp_path, microsoft, backend) == []
    assert _read(engine, tmp_path, microsoft, backend) == []

    assert _agent_read(engine) == [("reply-1", True)]
    assert _app(engine, app_id).acknowledged_at is not None
    assert microsoft.moves == [("reply-1", FOLDER_ID)]
    assert len(backend.specs) == 2


def test_an_unreachable_mailbox_while_reading_them_again_is_an_error_not_a_crash(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = _unread_confirmation(tmp_path, engine, microsoft)
    microsoft.move_failures.append(httpx2.ConnectError("connection reset by peer"))
    _with_folder(tmp_path, microsoft)
    backend = FakeBackend([_ack([app_id])] * 2)

    errors = _read(engine, tmp_path, microsoft, backend)

    assert len(errors) == 1 and FOLDER in errors[0]
    assert _agent_read(engine) == [("reply-1", False)]
    assert _read(engine, tmp_path, microsoft, backend) == []
    assert _agent_read(engine) == [("reply-1", True)]


def test_two_overlapping_runs_read_such_a_reply_once_one_records_what_it_says(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    _with_folder(tmp_path, microsoft)
    app_id = _unread_confirmation(tmp_path, engine, microsoft)
    hold = threading.Event()
    backend = FakeBackend([_ack([app_id])] * 2, hold=hold)
    errors: list[list[str]] = []
    runs = [
        threading.Thread(target=lambda: errors.append(_read(engine, tmp_path, microsoft, backend)))
        for _ in range(2)
    ]
    for run in runs:
        run.start()
    for _ in range(200):  # both runs wait for the model, neither has written
        if len(backend.specs) == 2:
            break
        time.sleep(0.05)
    hold.set()
    for run in runs:
        run.join(30)

    assert errors == [[], []]
    assert _agent_read(engine) == [("reply-1", True)]
    assert _app(engine, app_id).acknowledged_at is not None
    assert _mails_read(engine) == [("reply-1", "reply")]
