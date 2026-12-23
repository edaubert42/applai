"""A mail a person at the company writes records an exchange on its application (#1391), against a
fake Graph and model, on a real database."""

import threading
from pathlib import Path

import pytest
from fake_microsoft import FakeMicrosoft
from fake_microsoft import microsoft as microsoft  # fixture
from fastapi.testclient import TestClient
from reply_mails import (
    AT,
    PROPOSED,
    REFUSAL,
    STORED,
    agent_answer,
    application_of,
    board_row,
    changes_after_send,
    later_mail,
    mail_kinds_read,
    model_asked,
    read_the_replies,
    reply_mail,
    sent_application,
)
from sqlalchemy import Engine

from applai.agents import AgentError, AgentResult, FailureKind, FakeBackend, Usage

WRITES = "Brindille : je vous propose un premier échange, quels sont vos créneaux ?"
LATER_AT = f"{later_mail(WRITES, 'any').received:%Y-%m-%dT%H:%M:%SZ}"


def _placed(client: TestClient, app_id: int) -> tuple[str, str | None, str | None]:
    group, row = board_row(client, app_id)
    return group, row["exchange_at"], row["interview_at"]


@pytest.mark.parametrize("state", ["sent", "validated"])
def test_a_sure_exchange_records_the_mails_date_and_once_sent_it_is_in_exchanges(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient, state: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer", state=state)
    microsoft.mails.append(reply_mail(WRITES))
    backend = FakeBackend([agent_answer("exchange", [app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    application = application_of(engine, app_id)
    assert (application.state, application.exchange_at) == (state, STORED)
    assert application.acknowledged_at is None and application.refusal_quote is None
    assert changes_after_send(engine, app_id) == []
    assert "exchange" in backend.specs[0].json_schema["properties"]["kind"]["enum"]
    if state == "validated":
        assert _placed(client, app_id)[0] == "waiting"
        assert client.post(f"/api/applications/{app_id}/sent").status_code == 204
    assert _placed(client, app_id) == ("exchanges", AT, None)


def test_a_doubtful_interview_about_one_application_is_recorded_as_an_exchange(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(PROPOSED))
    backend = FakeBackend([agent_answer("interview", [app_id], sure=False)])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert _placed(client, app_id) == ("exchanges", AT, None)
    assert changes_after_send(engine, app_id) == []


@pytest.mark.parametrize(
    ("kind", "sure", "named"),
    [
        ("exchange", False, 1),
        ("exchange", True, 2),
        ("exchange", True, 0),
        ("interview", True, 2),
        ("interview", False, 2),
        ("interview", False, 0),
    ],
)
def test_a_doubtful_exchange_or_a_mail_not_naming_one_application_records_nothing(
    tmp_path: Path,
    engine: Engine,
    microsoft: FakeMicrosoft,
    client: TestClient,
    kind: str,
    sure: bool,
    named: int,
):
    ids = [sent_application(engine, "Brindille", title) for title in ("Data Engineer", "Analyst")]
    microsoft.mails.append(reply_mail(WRITES))
    backend = FakeBackend([agent_answer(kind, ids[:named], sure=sure)])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert [_placed(client, app_id) for app_id in ids] == [("sent", None, None)] * 2
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("Bonjour, je suis libre jeudi pour Brindille. Jeanne", "a mail the candidate wrote"),
        ("Réponse automatique : absent de Brindille jusqu'à lundi.", "an out-of-office reply"),
        (
            "Votre candidature chez Brindille a changé d'étape. Ne répondez pas à ce mail.",
            "a mail the hiring platform sends without a person's message",
        ),
        ("La lettre de Brindille : nos nouveautés de décembre.", "a newsletter"),
        ("3 nouvelles offres chez Brindille.", "a job alert"),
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
    exchange = prompt.partition('Answer kind "exchange"')[2].partition("Answer kind")[0]
    says, _, never = exchange.partition('Never answer "exchange" for')
    assert "« je vous propose un premier échange, quels sont vos créneaux ? »" in says
    assert named in never
    assert _placed(client, app_id) == ("sent", None, None)
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


def test_a_second_mail_keeps_the_first_date_and_an_interview_undone_puts_it_back_in_exchanges(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails += [reply_mail(WRITES), later_mail(WRITES, "reply-2")]
    backend = FakeBackend([agent_answer("exchange", [app_id])] * 2)
    assert read_the_replies(engine, tmp_path, microsoft, backend) == []
    assert _placed(client, app_id) == ("exchanges", AT, None) and len(backend.specs) == 2

    microsoft.mails.append(later_mail(PROPOSED, "reply-3"))
    invited = FakeBackend([agent_answer("interview", [app_id])])
    assert read_the_replies(engine, tmp_path, microsoft, invited) == []
    assert _placed(client, app_id) == ("interviews", AT, LATER_AT)

    assert client.delete(f"/api/applications/{app_id}/interview").status_code == 204
    assert _placed(client, app_id) == ("exchanges", AT, None)


def test_a_sure_refusal_read_later_refuses_the_application_and_keeps_its_exchange(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails += [reply_mail(WRITES), later_mail(REFUSAL, "reply-2")]
    answers = [agent_answer("exchange", [app_id]), agent_answer("refusal", [app_id])]

    assert read_the_replies(engine, tmp_path, microsoft, FakeBackend(answers)) == []

    assert changes_after_send(engine, app_id) == [("sent", "refused", "watch")]
    assert _placed(client, app_id) == ("refused", AT, None)


def test_after_the_candidates_undo_the_same_mail_is_not_recorded_again_and_a_new_one_is(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(WRITES))
    backend = FakeBackend([agent_answer("exchange", [app_id])] * 2)
    assert read_the_replies(engine, tmp_path, microsoft, backend) == []
    assert client.delete(f"/api/applications/{app_id}/exchange").status_code == 204

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []
    assert _placed(client, app_id) == ("sent", None, None) and len(backend.specs) == 1

    microsoft.mails.append(later_mail(WRITES, "reply-2"))
    assert read_the_replies(engine, tmp_path, microsoft, backend) == []
    assert _placed(client, app_id) == ("exchanges", LATER_AT, None)


def test_an_exchange_read_before_the_application_was_marked_sent_is_read_again_and_recorded(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    microsoft.mails.append(reply_mail(WRITES))
    assert read_the_replies(engine, tmp_path, microsoft, FakeBackend([])) == []
    app_id = sent_application(engine, "Brindille", "Data Engineer", state="validated")
    assert client.post(f"/api/applications/{app_id}/sent").status_code == 204
    backend = FakeBackend([agent_answer("exchange", [app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert _placed(client, app_id) == ("exchanges", AT, None)


@pytest.mark.parametrize("failure", ["error", "unreadable"])
def test_a_failed_agent_run_leaves_the_mail_unread_and_the_next_run_records_it_once(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient, failure: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(WRITES))
    failed: dict[str, AgentResult | Exception] = {
        "error": AgentError("mail_reply", FailureKind.API_ERROR),
        "unreadable": AgentResult(output={"kind": "exchange"}, usage=Usage(model="haiku")),
    }
    backend = FakeBackend([failed[failure], agent_answer("exchange", [app_id])])

    errors = read_the_replies(engine, tmp_path, microsoft, backend)

    assert len(errors) == 1 and "mail_reply" in errors[0]
    assert _placed(client, app_id) == ("sent", None, None) and mail_kinds_read(engine) == []

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []
    assert read_the_replies(engine, tmp_path, microsoft, backend) == []
    assert _placed(client, app_id) == ("exchanges", AT, None) and len(backend.specs) == 2
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


@pytest.mark.parametrize("click", [False, True], ids=["another run", "the candidate's click"])
def test_a_run_overlapping_another_or_the_candidates_click_leaves_one_date_and_loses_no_mail(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient, click: bool
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails += [reply_mail(WRITES), later_mail(WRITES, "reply-2")]
    hold = threading.Event()
    backend = FakeBackend([agent_answer("exchange", [app_id])] * 4, hold=hold)
    errors: list[list[str]] = []
    runs = [
        threading.Thread(
            target=lambda: errors.append(read_the_replies(engine, tmp_path, microsoft, backend))
        )
        for _ in range(1 if click else 2)
    ]
    for run in runs:
        run.start()
    model_asked(backend, len(runs))
    if click:
        assert client.post(f"/api/applications/{app_id}/exchange").status_code == 204
    clicked = _placed(client, app_id)
    hold.set()
    for run in runs:
        run.join(30)

    assert errors == [[]] * len(runs)
    assert _placed(client, app_id) == (clicked if click else ("exchanges", AT, None))
    assert (clicked[1] is not None) == click and clicked[1] not in (AT, LATER_AT)
    assert sorted(mail_kinds_read(engine)) == [("reply-1", "reply"), ("reply-2", "reply")]
    assert changes_after_send(engine, app_id) == []
