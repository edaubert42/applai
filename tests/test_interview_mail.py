"""A mail inviting to an interview records it on its application (#1390), against a fake Graph and
model, on a real database."""

import json
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
from fake_microsoft import CLIENT_ID, NOW, FakeMicrosoft, signed_in_mailbox
from fake_microsoft import microsoft as microsoft  # fixture
from fastapi.testclient import TestClient
from reply_mails import (
    AT,
    QUOTE,
    RECEIVED,
    REFUSAL,
    STORED,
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
from applai.models import Scan
from applai.pipeline.scan import run_scan
from applai.watch.scan import Watch

PROPOSED = (
    "Bonjour Jeanne, votre candidature chez Brindille a retenu notre attention : seriez-vous"
    " disponible jeudi pour un entretien de trente minutes ?"
)
VIDEO_CALL = (
    "Brindille / Jeanne Dupont : Data Engineer. Réunion Microsoft Teams, jeudi de 10 h à 10 h 30."
    " Rejoindre : https://teams.example.org/meet/brindille"
)


def _later(text: str, id: str, minutes: int = 30):
    mail = reply_mail(text, id)
    mail.received = RECEIVED + timedelta(minutes=minutes)
    return mail


def _placed(client: TestClient, app_id: int) -> tuple[str, str | None]:
    group, row = board_row(client, app_id)
    return group, row["interview_at"]


def _started(backend: FakeBackend, runs: int) -> None:
    """Wait until that many runs wait for the model: none has written yet."""
    for _ in range(200):
        if len(backend.specs) == runs:
            return
        time.sleep(0.05)
    raise AssertionError(f"{len(backend.specs)} agent runs started, not {runs}")


@pytest.mark.parametrize("text", [VIDEO_CALL, PROPOSED], ids=["video call", "proposed"])
def test_a_sure_invitation_records_the_mails_date_and_the_board_serves_it_in_interviews(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient, text: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(text))
    backend = FakeBackend([agent_answer("interview", [app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    application = application_of(engine, app_id)
    assert (application.state, application.interview_at) == ("sent", STORED)
    assert application.acknowledged_at is None and application.refusal_quote is None
    assert changes_after_send(engine, app_id) == []
    assert _placed(client, app_id) == ("interviews", AT)
    assert mail_kinds_read(engine) == [("reply-1", "reply")]
    spec = backend.specs[0]
    assert "interview" in spec.json_schema["properties"]["kind"]["enum"]
    assert json.loads(spec.input)["mail"]["text"] == text


def test_an_invitation_of_a_validated_application_is_recorded_and_marked_sent_it_is_in_interviews(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer", state="validated")
    microsoft.mails.append(reply_mail(PROPOSED))
    backend = FakeBackend([agent_answer("interview", [app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    application = application_of(engine, app_id)
    assert (application.state, application.interview_at) == ("validated", STORED)
    assert changes_after_send(engine, app_id) == []
    assert _placed(client, app_id)[0] != "interviews"

    assert client.post(f"/api/applications/{app_id}/sent").status_code == 204

    assert _placed(client, app_id) == ("interviews", AT)


@pytest.mark.parametrize("doubt", ["not sure", "two applications", "no application"])
def test_a_doubtful_invitation_or_one_not_naming_one_application_records_nothing(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient, doubt: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    other = sent_application(engine, "Brindille", "Analytics Engineer")
    microsoft.mails.append(reply_mail(PROPOSED))
    named = {"not sure": [app_id], "two applications": [app_id, other], "no application": []}
    answer = agent_answer("interview", named[doubt], sure=doubt != "not sure")

    assert read_the_replies(engine, tmp_path, microsoft, FakeBackend([answer])) == []

    for each in (app_id, other):
        assert _placed(client, each) == ("sent", None)
        assert application_of(engine, each).refusal_quote is None
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


def test_a_second_invitation_keeps_the_first_date(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    moved = _later("Brindille : votre entretien est déplacé à vendredi, 14 h.", "reply-2")
    microsoft.mails += [reply_mail(PROPOSED), moved]
    backend = FakeBackend([agent_answer("interview", [app_id])] * 2)

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert len(backend.specs) == 2
    assert application_of(engine, app_id).interview_at == STORED


def test_an_invitation_after_the_candidates_own_click_keeps_the_clicks_date(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    assert client.post(f"/api/applications/{app_id}/interview").status_code == 204
    clicked = _placed(client, app_id)
    assert clicked[0] == "interviews" and clicked[1] != AT
    microsoft.mails.append(reply_mail(PROPOSED))
    backend = FakeBackend([agent_answer("interview", [app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert _placed(client, app_id) == clicked and len(backend.specs) == 1


@pytest.mark.parametrize(
    ("text", "named"),
    [
        (
            "Bonjour, je confirme ma venue à l'entretien chez Brindille. Jeanne Dupont",
            "a mail the candidate wrote",
        ),
        ("Réponse automatique : absent de Brindille jusqu'à lundi.", "an out-of-office reply"),
        ("Brindille vous invite à son webinaire carrières sur Teams.", "a webinar or a job fair"),
        ("Brindille vous invite à passer un test technique en ligne.", "a test"),
        ("Brindille : merci de nous envoyer vos diplômes.", "a request for documents"),
        (
            "Brindille : nous reviendrons vers vous pour un éventuel entretien.",
            "« nous reviendrons vers vous pour un éventuel entretien »",
        ),
        (
            "Brindille : je vous propose un premier échange, quels sont vos créneaux ?",
            "« je vous propose un premier échange, quels sont vos créneaux ? »",
        ),
        ("Brindille : l'entretien de jeudi est annulé.", "a cancelled interview"),
    ],
)
def test_a_near_miss_answered_other_records_nothing_and_the_prompt_names_it(
    tmp_path: Path,
    engine: Engine,
    microsoft: FakeMicrosoft,
    client: TestClient,
    text: str,
    named: str,
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(text))
    backend = FakeBackend([agent_answer("other", [app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    prompt = " ".join(backend.specs[0].system_prompt.split())
    assert named in prompt.partition('Never answer "interview" for')[2].partition("Answer kind")[0]
    assert _placed(client, app_id) == ("sent", None)
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


def test_after_the_candidates_undo_the_same_mail_is_not_recorded_again_and_a_new_one_is(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(PROPOSED))
    backend = FakeBackend([agent_answer("interview", [app_id])] * 2)
    assert read_the_replies(engine, tmp_path, microsoft, backend) == []
    assert client.delete(f"/api/applications/{app_id}/interview").status_code == 204

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert _placed(client, app_id) == ("sent", None) and len(backend.specs) == 1

    microsoft.mails.append(_later(VIDEO_CALL, "reply-2"))
    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    later = f"{RECEIVED + timedelta(minutes=30):%Y-%m-%dT%H:%M:%SZ}"
    assert _placed(client, app_id) == ("interviews", later)


def test_a_sure_refusal_read_later_refuses_the_application_and_keeps_its_interview(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails += [reply_mail(PROPOSED), _later(REFUSAL, "reply-2")]
    answers = [agent_answer("interview", [app_id]), agent_answer("refusal", [app_id])]

    assert read_the_replies(engine, tmp_path, microsoft, FakeBackend(answers)) == []

    assert changes_after_send(engine, app_id) == [("sent", "refused", "watch")]
    assert _placed(client, app_id) == ("refused", AT)
    assert board_row(client, app_id)[1]["refusal_quote"] == QUOTE


@pytest.mark.parametrize(("days", "read"), [(2, True), (4, False)])
def test_an_invitation_received_at_most_3_days_before_the_send_is_read_again_and_recorded(
    tmp_path: Path,
    engine: Engine,
    microsoft: FakeMicrosoft,
    client: TestClient,
    days: int,
    read: bool,
):
    mail = reply_mail(PROPOSED)
    mail.received = NOW - timedelta(days=days)
    microsoft.mails.append(mail)
    assert read_the_replies(engine, tmp_path, microsoft, FakeBackend([])) == []
    app_id = sent_application(engine, "Brindille", "Data Engineer", state="validated")
    assert client.post(f"/api/applications/{app_id}/sent").status_code == 204
    backend = FakeBackend([agent_answer("interview", [app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []
    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert len(backend.specs) == int(read)
    dated = ("interviews", f"{mail.received:%Y-%m-%dT%H:%M:%SZ}")
    assert _placed(client, app_id) == (dated if read else ("sent", None))
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


@pytest.mark.parametrize("failure", ["error", "unreadable"])
def test_a_failed_agent_run_leaves_the_mail_unread_shows_and_the_next_run_records_it_once(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient, failure: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    signed_in_mailbox(tmp_path, microsoft)
    microsoft.mails.append(reply_mail(PROPOSED))
    failed: dict[str, AgentResult | Exception] = {
        "error": AgentError("mail_reply", FailureKind.API_ERROR),
        "unreadable": AgentResult(output={"kind": "interview"}, usage=Usage(model="haiku")),
    }
    backend = FakeBackend([failed[failure], agent_answer("interview", [app_id])])
    watch = Watch(http=microsoft.client, runner=AgentRunner(backend), ms_client_id=CLIENT_ID)

    found = run_scan(engine, tmp_path, watch)

    assert _placed(client, app_id) == ("sent", None) and mail_kinds_read(engine) == []
    shown = [e for e in found.errors if e.startswith("A reply ")]
    assert len(shown) == 1 and "mail_reply" in shown[0]
    with Session(engine) as session, session.begin():
        session.add(
            Scan(
                user_id=1,
                by_hand=False,
                started_at=NOW.replace(tzinfo=None),
                finished_at=NOW.replace(tzinfo=None),
                errors=found.errors,
            )
        )
    mailbox = client.get("/api/services").json()["mailbox"][0]
    assert mailbox["state"] == "red" and shown[0] in mailbox["last_error"]

    run_scan(engine, tmp_path, watch)
    run_scan(engine, tmp_path, watch)

    assert _placed(client, app_id) == ("interviews", AT) and len(backend.specs) == 2
    assert changes_after_send(engine, app_id) == []
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


def test_two_overlapping_runs_on_the_same_invitation_leave_one_date_and_lose_no_mail(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails += [reply_mail(PROPOSED), _later(VIDEO_CALL, "reply-2")]
    hold = threading.Event()
    backend = FakeBackend([agent_answer("interview", [app_id])] * 4, hold=hold)
    errors: list[list[str]] = []
    runs = [
        threading.Thread(
            target=lambda: errors.append(read_the_replies(engine, tmp_path, microsoft, backend))
        )
        for _ in range(2)
    ]
    for run in runs:
        run.start()
    _started(backend, 2)
    hold.set()
    for run in runs:
        run.join(30)

    assert errors == [[], []]
    assert application_of(engine, app_id).interview_at == STORED
    assert changes_after_send(engine, app_id) == []
    assert sorted(mail_kinds_read(engine)) == [("reply-1", "reply"), ("reply-2", "reply")]


def test_a_run_overlapping_the_candidates_click_keeps_the_clicks_date_and_records_the_mail(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(PROPOSED))
    hold = threading.Event()
    backend = FakeBackend([agent_answer("interview", [app_id])], hold=hold)
    run = threading.Thread(target=read_the_replies, args=(engine, tmp_path, microsoft, backend))
    run.start()
    _started(backend, 1)
    assert client.post(f"/api/applications/{app_id}/interview").status_code == 204
    clicked = _placed(client, app_id)
    hold.set()
    run.join(30)

    assert _placed(client, app_id) == clicked and clicked[1] != AT
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


def test_a_click_after_the_run_and_a_slower_run_after_the_undo_change_nothing(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(PROPOSED))
    hold = threading.Event()
    slow = FakeBackend([agent_answer("interview", [app_id])], hold=hold)
    run = threading.Thread(target=read_the_replies, args=(engine, tmp_path, microsoft, slow))
    run.start()
    _started(slow, 1)
    fast = FakeBackend([agent_answer("interview", [app_id])])
    assert read_the_replies(engine, tmp_path, microsoft, fast) == []
    assert client.post(f"/api/applications/{app_id}/interview").status_code == 409
    assert _placed(client, app_id) == ("interviews", AT)
    assert client.delete(f"/api/applications/{app_id}/interview").status_code == 204
    hold.set()
    run.join(30)

    assert _placed(client, app_id) == ("sent", None)
    assert mail_kinds_read(engine) == [("reply-1", "reply")]
