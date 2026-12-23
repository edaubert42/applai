"""A refusal mail moves its sent application to refused (#797), against a fake Graph and model."""

import json
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
from fake_microsoft import CLIENT_ID, NOW, FakeMicrosoft, alert_mail, signed_in_mailbox
from fake_microsoft import microsoft as microsoft  # fixture
from fastapi.testclient import TestClient
from reply_mails import (
    ACKNOWLEDGMENT,
    GITHUB,
    INTERVIEW,
    QUOTE,
    RECEIVED,
    REFUSAL,
    SENT_AT,
    agent_answer,
    application_of,
    board_row,
    changes_after_send,
    mail_kinds_read,
    read_the_replies,
    reply_mail,
    sent_application,
)
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.app import create_app
from applai.models import Application, Scan
from applai.orchestrator import Actor, move
from applai.pipeline.scan import run_scan
from applai.watch.mail import read_alerts
from applai.watch.scan import Watch


def test_a_sure_refusal_moves_its_sent_application_to_refused_by_the_watch_and_serves_the_quote(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(REFUSAL))
    backend = FakeBackend([agent_answer("refusal", [app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert changes_after_send(engine, app_id) == [("sent", "refused", "watch")]
    group, row = board_row(client, app_id)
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
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


def test_a_mail_naming_no_sent_applications_company_calls_no_model_and_is_recorded_read(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail("Les soldes d'hiver commencent : -30 % sur tout le rayon."))
    backend = FakeBackend([])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []
    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert backend.specs == []
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


def test_a_github_notification_naming_the_company_is_never_downloaded_the_mail_after_it_is_read(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    notification = reply_mail(REFUSAL, "github-1")
    notification.sender = GITHUB
    microsoft.mails += [notification, reply_mail("Les soldes d'hiver commencent.")]
    backend = FakeBackend([])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert microsoft.listed == ["reply-1"]
    assert backend.specs == [] and application_of(engine, app_id).state == "sent"
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


@pytest.mark.parametrize("doubt", ["not sure", "two applications"])
def test_a_doubtful_refusal_moves_nothing_shows_a_probable_refusal_and_confirm_refuses_it(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient, doubt: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    other = sent_application(engine, "Brindille", "Analytics Engineer")
    microsoft.mails.append(reply_mail(REFUSAL))
    named = [app_id] if doubt == "not sure" else [app_id, other]
    backend = FakeBackend([agent_answer("refusal", named, sure=doubt != "not sure")])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    for each in named:
        assert changes_after_send(engine, each) == []
        group, row = board_row(client, each)
        assert (group, row["refusal_quote"]) == ("sent", QUOTE)
    assert client.post(f"/api/applications/{app_id}/refusal").status_code == 204  # « Confirmer »
    assert changes_after_send(engine, app_id) == [("sent", "refused", "candidate")]
    assert board_row(client, app_id)[1]["refusal_quote"] == QUOTE


@pytest.mark.parametrize("state", ["validated", "dropped", "refused"])
def test_a_refusal_for_an_application_that_is_not_sent_moves_nothing(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, state: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer", state=state)
    microsoft.mails.append(reply_mail(REFUSAL))
    backend = FakeBackend([agent_answer("refusal", [app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    # The filter knows validated and sent applications only (#833); a refusal moves a sent one.
    assert len(backend.specs) == (state == "validated")
    application = application_of(engine, app_id)
    assert application.state == state and changes_after_send(engine, app_id) == []
    assert application.refusal_quote is None
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


def test_an_application_the_candidate_refuses_during_the_model_call_is_not_moved_again(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(REFUSAL))
    hold = threading.Event()
    backend = FakeBackend([agent_answer("refusal", [app_id])], hold=hold)
    run = threading.Thread(target=read_the_replies, args=(engine, tmp_path, microsoft, backend))
    run.start()
    assert backend.started.wait(10)
    with Session(engine) as session, session.begin():
        move(session, session.get_one(Application, app_id), "refused", Actor.CANDIDATE)
    hold.set()
    run.join(10)

    assert changes_after_send(engine, app_id) == [("sent", "refused", "candidate")]
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


@pytest.mark.parametrize("failure", ["error", "timeout", "unreadable"])
def test_a_failed_model_call_leaves_it_sent_the_mail_unread_shows_and_a_retry_moves_it_once(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, failure: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    signed_in_mailbox(tmp_path, microsoft)
    microsoft.mails.append(reply_mail(REFUSAL))
    failed: AgentResult | Exception = {
        "error": AgentError("mail_reply", FailureKind.API_ERROR),
        "timeout": AgentError("mail_reply", FailureKind.TIMEOUT),
        "unreadable": AgentResult(output={"kind": "maybe"}, usage=Usage(model="haiku")),
    }[failure]
    backend = FakeBackend([failed, agent_answer("refusal", [app_id])])
    watch = Watch(http=microsoft.client, runner=AgentRunner(backend), ms_client_id=CLIENT_ID)

    found = run_scan(engine, tmp_path, watch)

    assert application_of(engine, app_id).state == "sent" and mail_kinds_read(engine) == []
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

    assert changes_after_send(engine, app_id) == [("sent", "refused", "watch")]
    assert mail_kinds_read(engine) == [("reply-1", "reply")]
    assert len(backend.specs) == 2


def test_two_overlapping_runs_record_the_mail_once_and_move_the_application_once(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(REFUSAL))
    hold = threading.Event()
    backend = FakeBackend([agent_answer("refusal", [app_id])] * 2, hold=hold)
    errors: list[list[str]] = []
    runs = [
        threading.Thread(
            target=lambda: errors.append(read_the_replies(engine, tmp_path, microsoft, backend))
        )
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
    assert changes_after_send(engine, app_id) == [("sent", "refused", "watch")]
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


def test_after_the_candidates_undo_the_next_run_does_not_move_it_again(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(REFUSAL))
    backend = FakeBackend([agent_answer("refusal", [app_id])] * 2)
    read_the_replies(engine, tmp_path, microsoft, backend)

    assert client.delete(f"/api/applications/{app_id}/refusal").status_code == 204
    read_the_replies(engine, tmp_path, microsoft, backend)

    undone = [("sent", "refused", "watch"), ("refused", "sent", "candidate")]
    assert changes_after_send(engine, app_id) == undone
    group, row = board_row(client, app_id)
    assert (group, row["refusal_quote"], row["refusal_received_at"]) == ("sent", None, None)
    assert len(backend.specs) == 1


def test_the_prompt_answers_refusal_only_for_a_decline_and_only_the_refusal_mail_moves(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    brindille = sent_application(engine, "Brindille", "Data Engineer")
    pivoine = sent_application(engine, "Pivoine Analytics", "Data Analyst")
    microsoft.mails += [
        reply_mail(ACKNOWLEDGMENT, "reply-1"),
        reply_mail(INTERVIEW, "reply-2", "Entretien"),
        reply_mail(REFUSAL, "reply-3"),
    ]
    backend = FakeBackend([
        agent_answer("other", [brindille]), agent_answer("interview", [pivoine]),
        agent_answer("refusal", [brindille]),
    ])  # fmt: skip

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    prompt = backend.specs[0].system_prompt
    assert "only when the company declines the application" in prompt
    for never in ("acknowledgment of receipt", "job alert", "newsletter"):
        assert never in prompt
    texts = [json.loads(spec.input)["mail"]["text"] for spec in backend.specs]
    assert texts == [ACKNOWLEDGMENT, INTERVIEW, REFUSAL]
    assert changes_after_send(engine, brindille) == [("sent", "refused", "watch")]
    assert changes_after_send(engine, pivoine) == []


def test_replies_read_later_do_not_hide_an_alert_received_before_them(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    microsoft.mails.append(reply_mail("Les soldes d'hiver commencent.", "reply-1"))
    read_the_replies(engine, tmp_path, microsoft, FakeBackend([]))
    microsoft.mails.append(alert_mail("lesjeudis", RECEIVED - timedelta(minutes=5)))

    read_alerts(engine, signed_in_mailbox(tmp_path, microsoft))

    assert sorted(mail_kinds_read(engine))[0][1] == "alert"
