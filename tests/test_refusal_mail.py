"""A refusal mail moves its sent application to refused (#797), against a fake Graph and model."""

import json
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_mail import (  # type: ignore[import-not-found]
    CLIENT_ID,
    NOW,
    FakeMicrosoft,
    Mail,
    _alert,  # pyright: ignore[reportPrivateUsage]
    _signed_in,  # pyright: ignore[reportPrivateUsage]
)
from test_mail import engine as engine  # type: ignore[import-not-found]  # fixture
from test_mail import microsoft as microsoft  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.app import create_app
from applai.models import Application, MailRead, Offer, Scan, StateChange
from applai.orchestrator import Actor, move
from applai.pipeline.scan import run_scan
from applai.watch.mail import read_alerts
from applai.watch.replies import read_replies
from applai.watch.scan import Watch

RECEIVED, SENT_AT = NOW - timedelta(hours=1), NOW - timedelta(days=9)
QUOTE = "nous ne donnerons pas suite à votre candidature"
# The three kinds of mail a sent application gets back, from fictional companies.
REFUSAL = (
    "Bonjour Jeanne, merci pour l'intérêt porté à Brindille. Après étude de votre profil,"
    f" {QUOTE} pour le poste de Data Engineer. Bonne continuation, l'équipe Brindille."
)
ACKNOWLEDGMENT = (
    "Bonjour Jeanne, nous avons bien reçu votre candidature au poste de Data Engineer chez"
    " Brindille. Notre équipe l'étudie et revient vers vous sous deux semaines."
)
INTERVIEW = (
    "Bonjour Jeanne, votre candidature chez Pivoine Analytics a retenu notre attention :"
    " seriez-vous disponible jeudi pour un premier entretien de trente minutes ?"
)


def _sent(engine: Engine, company: str, title: str, state: str = "sent") -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/{company}/{title}", title=title,
                      company=company)  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state)
        session.add(application)
        session.flush()
        session.add(StateChange(user_id=1, offer_id=offer.id, application_id=application.id,
                                from_state="validated", to_state="sent", actor="candidate",
                                changed_at=SENT_AT.replace(tzinfo=None)))  # fmt: skip
        return application.id


def _mail(text: str, id: str = "reply-1", subject: str = "Votre candidature") -> Mail:
    return Mail(id, "talents@example.org", RECEIVED, text, subject)


def _answer(kind: str, applications: list[int], sure: bool = True) -> AgentResult:
    output = {"kind": kind, "applications": applications, "sure": sure, "quote": QUOTE}
    return AgentResult(output=output, usage=Usage(model="claude-haiku-5-5"))


def _read(engine: Engine, tmp_path: Path, microsoft: FakeMicrosoft, backend: FakeBackend):
    return read_replies(engine, _signed_in(tmp_path, microsoft), AgentRunner(backend), tmp_path)


def _app(engine: Engine, app_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, app_id)


def _changes(engine: Engine, app_id: int) -> list[tuple[str | None, str, str]]:
    with Session(engine) as session:
        rows = session.scalars(select(StateChange).where(
            StateChange.application_id == app_id, StateChange.from_state != "validated"
        ).order_by(StateChange.id))  # fmt: skip  # those after the send _sent records
        return [(c.from_state, c.to_state, c.actor) for c in rows]


def _mails_read(engine: Engine) -> list[tuple[str, str]]:
    with Session(engine) as session:
        return [(m.message_id, m.kind) for m in session.scalars(select(MailRead))]


@pytest.fixture
def client(tmp_path: Path, engine: Engine) -> Iterator[TestClient]:
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _row(client: TestClient, app_id: int) -> tuple[str, dict[str, Any]]:
    board = client.get("/api/applications").json()
    return next((g, r) for g, rows in board.items() for r in rows if r["id"] == app_id)


def test_a_sure_refusal_moves_its_sent_application_to_refused_by_the_watch_and_serves_the_quote(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(REFUSAL))
    backend = FakeBackend([_answer("refusal", [app_id])])

    assert _read(engine, tmp_path, microsoft, backend) == []

    assert _changes(engine, app_id) == [("sent", "refused", "watch")]
    group, row = _row(client, app_id)
    assert group == "refused"
    assert row["refusal_quote"] == QUOTE
    assert row["refusal_received_at"] == f"{RECEIVED:%Y-%m-%dT%H:%M:%SZ}"
    spec = backend.specs[0]
    assert (spec.model, spec.effort) == ("claude-haiku-5-5", "low")
    given = json.loads(spec.input)
    sent_on = f"{SENT_AT:%Y-%m-%d}"
    named = {"id": app_id, "company": "Brindille", "title": "Data Engineer", "state": "sent",
             "sent_on": sent_on}  # fmt: skip
    assert given["applications"] == [named]
    assert QUOTE in given["mail"]["text"]
    assert _mails_read(engine) == [("reply-1", "reply")]


def test_a_mail_naming_no_sent_applications_company_calls_no_model_and_is_recorded_read(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail("Les soldes d'hiver commencent : -30 % sur tout le rayon."))
    backend = FakeBackend([])

    assert _read(engine, tmp_path, microsoft, backend) == []
    assert _read(engine, tmp_path, microsoft, backend) == []

    assert backend.specs == []
    assert _mails_read(engine) == [("reply-1", "reply")]


@pytest.mark.parametrize("doubt", ["not sure", "two applications"])
def test_a_doubtful_refusal_moves_nothing_shows_a_probable_refusal_and_confirm_refuses_it(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient, doubt: str
):
    app_id = _sent(engine, "Brindille", "Data Engineer")
    other = _sent(engine, "Brindille", "Analytics Engineer")
    microsoft.mails.append(_mail(REFUSAL))
    named = [app_id] if doubt == "not sure" else [app_id, other]
    backend = FakeBackend([_answer("refusal", named, sure=doubt != "not sure")])

    assert _read(engine, tmp_path, microsoft, backend) == []

    for each in named:
        assert _changes(engine, each) == []
        group, row = _row(client, each)
        assert (group, row["refusal_quote"]) == ("sent", QUOTE)
    assert client.post(f"/api/applications/{app_id}/refusal").status_code == 204  # « Confirmer »
    assert _changes(engine, app_id) == [("sent", "refused", "candidate")]
    assert _row(client, app_id)[1]["refusal_quote"] == QUOTE


@pytest.mark.parametrize("state", ["validated", "dropped", "refused"])
def test_a_refusal_for_an_application_that_is_not_sent_moves_nothing(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, state: str
):
    app_id = _sent(engine, "Brindille", "Data Engineer", state=state)
    microsoft.mails.append(_mail(REFUSAL))
    backend = FakeBackend([_answer("refusal", [app_id])])

    assert _read(engine, tmp_path, microsoft, backend) == []

    # The filter knows validated and sent applications only (#833); a refusal moves a sent one.
    assert len(backend.specs) == (state == "validated")
    application = _app(engine, app_id)
    assert application.state == state and _changes(engine, app_id) == []
    assert application.refusal_quote is None
    assert _mails_read(engine) == [("reply-1", "reply")]


def test_an_application_the_candidate_refuses_during_the_model_call_is_not_moved_again(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(REFUSAL))
    hold = threading.Event()
    backend = FakeBackend([_answer("refusal", [app_id])], hold=hold)
    run = threading.Thread(target=_read, args=(engine, tmp_path, microsoft, backend))
    run.start()
    assert backend.started.wait(10)
    with Session(engine) as session, session.begin():
        move(session, session.get_one(Application, app_id), "refused", Actor.CANDIDATE)
    hold.set()
    run.join(10)

    assert _changes(engine, app_id) == [("sent", "refused", "candidate")]
    assert _mails_read(engine) == [("reply-1", "reply")]


@pytest.mark.parametrize("failure", ["error", "timeout", "unreadable"])
def test_a_failed_model_call_leaves_it_sent_the_mail_unread_shows_and_a_retry_moves_it_once(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, failure: str
):
    app_id = _sent(engine, "Brindille", "Data Engineer")
    _signed_in(tmp_path, microsoft)
    microsoft.mails.append(_mail(REFUSAL))
    failed: AgentResult | Exception = {
        "error": AgentError("mail_reply", FailureKind.API_ERROR),
        "timeout": AgentError("mail_reply", FailureKind.TIMEOUT),
        "unreadable": AgentResult(output={"kind": "maybe"}, usage=Usage(model="haiku")),
    }[failure]
    backend = FakeBackend([failed, _answer("refusal", [app_id])])
    watch = Watch(http=microsoft.client, runner=AgentRunner(backend), ms_client_id=CLIENT_ID)

    found = run_scan(engine, tmp_path, watch)

    assert _app(engine, app_id).state == "sent" and _mails_read(engine) == []
    shown = [e for e in found.errors if e.startswith("A reply ")]
    assert len(shown) == 1 and "mail_reply" in shown[0]
    with Session(engine) as session, session.begin():
        session.add(Scan(user_id=1, by_hand=False, started_at=NOW.replace(tzinfo=None),
                         finished_at=NOW.replace(tzinfo=None), errors=found.errors))  # fmt: skip
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        mailbox = client.get("/api/services").json()["mailbox"][0]
    assert mailbox["state"] == "red" and shown[0] in mailbox["last_error"]

    run_scan(engine, tmp_path, watch)
    run_scan(engine, tmp_path, watch)

    assert _changes(engine, app_id) == [("sent", "refused", "watch")]
    assert _mails_read(engine) == [("reply-1", "reply")]
    assert len(backend.specs) == 2


def test_two_overlapping_runs_record_the_mail_once_and_move_the_application_once(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(REFUSAL))
    hold = threading.Event()
    backend = FakeBackend([_answer("refusal", [app_id])] * 2, hold=hold)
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
    assert _changes(engine, app_id) == [("sent", "refused", "watch")]
    assert _mails_read(engine) == [("reply-1", "reply")]


def test_after_the_candidates_undo_the_next_run_does_not_move_it_again(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(REFUSAL))
    backend = FakeBackend([_answer("refusal", [app_id])] * 2)
    _read(engine, tmp_path, microsoft, backend)

    assert client.delete(f"/api/applications/{app_id}/refusal").status_code == 204
    _read(engine, tmp_path, microsoft, backend)

    undone = [("sent", "refused", "watch"), ("refused", "sent", "candidate")]
    assert _changes(engine, app_id) == undone
    group, row = _row(client, app_id)
    assert (group, row["refusal_quote"], row["refusal_received_at"]) == ("sent", None, None)
    assert len(backend.specs) == 1


def test_the_prompt_answers_refusal_only_for_a_decline_and_only_the_refusal_mail_moves(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    brindille = _sent(engine, "Brindille", "Data Engineer")
    pivoine = _sent(engine, "Pivoine Analytics", "Data Analyst")
    microsoft.mails += [
        _mail(ACKNOWLEDGMENT, "reply-1"),
        _mail(INTERVIEW, "reply-2", "Entretien"),
        _mail(REFUSAL, "reply-3"),
    ]
    backend = FakeBackend([
        _answer("other", [brindille]), _answer("other", [pivoine]),
        _answer("refusal", [brindille]),
    ])  # fmt: skip

    assert _read(engine, tmp_path, microsoft, backend) == []

    prompt = backend.specs[0].system_prompt
    assert "only when the company declines the application" in prompt
    for never in ("acknowledgment of receipt", "job alert", "newsletter"):
        assert never in prompt
    texts = [json.loads(spec.input)["mail"]["text"] for spec in backend.specs]
    assert texts == [ACKNOWLEDGMENT, INTERVIEW, REFUSAL]
    assert _changes(engine, brindille) == [("sent", "refused", "watch")]
    assert _changes(engine, pivoine) == []


def test_replies_read_later_do_not_hide_an_alert_received_before_them(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    microsoft.mails.append(_mail("Les soldes d'hiver commencent.", "reply-1"))
    _read(engine, tmp_path, microsoft, FakeBackend([]))
    microsoft.mails.append(_alert("lesjeudis", RECEIVED - timedelta(minutes=5)))

    read_alerts(engine, _signed_in(tmp_path, microsoft))

    assert sorted(_mails_read(engine))[0][1] == "alert"
