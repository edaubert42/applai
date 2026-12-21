"""An acknowledgment mail records when the company confirmed it received the application (#833),
against a fake Graph and model, on a real database."""

import json
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
from fake_microsoft import FakeMicrosoft
from fake_microsoft import microsoft as microsoft  # fixture
from fastapi.testclient import TestClient
from reply_mails import (
    ACKNOWLEDGMENT,
    RECEIVED,
    STORED,
    acknowledgment_answer,
    application_of,
    board_row,
    changes_after_send,
    mail_kinds_read,
    read_the_replies,
    reply_mail,
    sent_application,
)
from sqlalchemy import Engine

from applai.agents import AgentError, AgentResult, AgentSpec, FailureKind, FakeBackend

AT = f"{RECEIVED:%Y-%m-%dT%H:%M:%SZ}"


def test_a_sure_acknowledgment_of_a_sent_application_records_the_mails_date_and_moves_nothing(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(ACKNOWLEDGMENT))
    backend = FakeBackend([acknowledgment_answer([app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert changes_after_send(engine, app_id) == []
    group, row = board_row(client, app_id)
    assert (group, row["acknowledged_at"], row["refusal_quote"]) == ("sent", AT, None)
    spec = backend.specs[0]
    assert "acknowledgment" in spec.json_schema["properties"]["kind"]["enum"]
    assert 'Answer kind "acknowledgment"' in spec.system_prompt
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


def test_an_acknowledgment_of_a_validated_application_is_recorded_and_it_stays_validated(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = sent_application(engine, "Brindille", "Data Engineer", state="validated")
    microsoft.mails.append(reply_mail(ACKNOWLEDGMENT))
    backend = FakeBackend([acknowledgment_answer([app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    given = json.loads(backend.specs[0].input)["applications"]
    assert [(a["id"], a["state"]) for a in given] == [(app_id, "validated")]
    application = application_of(engine, app_id)
    assert application.state == "validated" and changes_after_send(engine, app_id) == []
    assert application.acknowledged_at == STORED


@pytest.mark.parametrize("company", ["Brindille France", "Brindille en France"])
def test_a_mail_naming_the_company_without_its_country_reaches_the_agent_and_is_recorded(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, company: str
):
    app_id = sent_application(engine, company, "Data Engineer")
    microsoft.mails.append(reply_mail(ACKNOWLEDGMENT))
    backend = FakeBackend([acknowledgment_answer([app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert len(backend.specs) == 1
    assert application_of(engine, app_id).acknowledged_at == STORED


def test_a_mail_naming_another_company_of_the_same_country_does_not_reach_the_agent(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = sent_application(engine, "Brindille France", "Data Engineer")
    microsoft.mails.append(
        reply_mail("Bonjour Jeanne, Pivoine France a bien reçu votre candidature.")
    )
    backend = FakeBackend([])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert backend.specs == []
    assert application_of(engine, app_id).acknowledged_at is None
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


@pytest.mark.parametrize("doubt", ["not sure", "two applications"])
def test_a_doubtful_acknowledgment_or_one_naming_several_applications_records_nothing(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, doubt: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    other = sent_application(engine, "Brindille", "Analytics Engineer")
    microsoft.mails.append(reply_mail(ACKNOWLEDGMENT))
    named = [app_id] if doubt == "not sure" else [app_id, other]
    backend = FakeBackend([acknowledgment_answer(named, sure=doubt != "not sure")])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    for each in (app_id, other):
        application = application_of(engine, each)
        assert (application.state, application.acknowledged_at) == ("sent", None)
        assert application.refusal_quote is None
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


def test_a_second_acknowledgment_keeps_the_first_date(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    later = reply_mail(ACKNOWLEDGMENT, "reply-2")
    later.received = RECEIVED + timedelta(minutes=30)
    microsoft.mails += [reply_mail(ACKNOWLEDGMENT), later]
    backend = FakeBackend([acknowledgment_answer([app_id])] * 2)

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert len(backend.specs) == 2
    assert application_of(engine, app_id).acknowledged_at == STORED


def test_a_failed_model_call_leaves_the_mail_unread_and_a_retry_records_it_once(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(ACKNOWLEDGMENT))
    failed = AgentError("mail_reply", FailureKind.API_ERROR)
    backend = FakeBackend([failed, acknowledgment_answer([app_id])])

    errors = read_the_replies(engine, tmp_path, microsoft, backend)

    assert len(errors) == 1 and "mail_reply" in errors[0]  # the scan shows it (test_refusal_mail)
    assert application_of(engine, app_id).acknowledged_at is None and mail_kinds_read(engine) == []

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []
    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    application = application_of(engine, app_id)
    assert (application.state, application.acknowledged_at) == ("sent", STORED)
    assert mail_kinds_read(engine) == [("reply-1", "reply")]
    assert len(backend.specs) == 2


class _AcknowledgesWhatItIsGiven(FakeBackend):
    """Answers each mail as a sure acknowledgment of the one application it is given."""

    def run(self, spec: AgentSpec) -> AgentResult:
        super().run(spec)
        return acknowledgment_answer([json.loads(spec.input)["applications"][0]["id"]])


def test_two_overlapping_runs_record_each_acknowledgment_once_and_keep_both_mails(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    brindille = sent_application(engine, "Brindille", "Data Engineer")
    pivoine = sent_application(engine, "Pivoine Analytics", "Data Analyst")
    microsoft.mails += [
        reply_mail(ACKNOWLEDGMENT, "reply-1"),
        reply_mail("Pivoine Analytics a bien reçu votre candidature.", "reply-2"),
    ]
    hold = threading.Event()
    backend = _AcknowledgesWhatItIsGiven([acknowledgment_answer([])] * 4, hold=hold)
    errors: list[list[str]] = []
    runs = [
        threading.Thread(
            target=lambda: errors.append(read_the_replies(engine, tmp_path, microsoft, backend))
        )
        for _ in range(2)
    ]
    for run in runs:
        run.start()
    for _ in range(200):  # both runs wait for the model on the first mail, neither has written
        if len(backend.specs) == 2:
            break
        time.sleep(0.05)
    hold.set()
    for run in runs:
        run.join(30)

    assert errors == [[], []]
    assert sorted(mail_kinds_read(engine)) == [("reply-1", "reply"), ("reply-2", "reply")]
    for app_id in (brindille, pivoine):
        application = application_of(engine, app_id)
        assert (application.state, application.acknowledged_at) == ("sent", STORED)
