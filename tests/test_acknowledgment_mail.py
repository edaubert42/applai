"""An acknowledgment mail records when the company confirmed it received the application (#833),
against a fake Graph and model, on a real database."""

import json
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_mail import FakeMicrosoft  # type: ignore[import-not-found]
from test_mail import engine as engine  # type: ignore[import-not-found]  # fixture
from test_mail import microsoft as microsoft  # type: ignore[import-not-found]  # fixture
from test_refusal_mail import (  # type: ignore[import-not-found]
    ACKNOWLEDGMENT,
    RECEIVED,
    _app,  # pyright: ignore[reportPrivateUsage]
    _changes,  # pyright: ignore[reportPrivateUsage]
    _mail,  # pyright: ignore[reportPrivateUsage]
    _mails_read,  # pyright: ignore[reportPrivateUsage]
    _read,  # pyright: ignore[reportPrivateUsage]
    _row,  # pyright: ignore[reportPrivateUsage]
    _sent,  # pyright: ignore[reportPrivateUsage]
)
from test_refusal_mail import client as client  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentError, AgentResult, AgentSpec, FailureKind, FakeBackend, Usage

SAID = "nous avons bien reçu votre candidature au poste de Data Engineer"
AT = f"{RECEIVED:%Y-%m-%dT%H:%M:%SZ}"
STORED = RECEIVED.replace(tzinfo=None)  # as the database keeps it


def _ack(applications: list[int], sure: bool = True) -> AgentResult:
    output = {"kind": "acknowledgment", "applications": applications, "sure": sure, "quote": SAID}
    return AgentResult(output=output, usage=Usage(model="claude-haiku-5-5"))


def test_a_sure_acknowledgment_of_a_sent_application_records_the_mails_date_and_moves_nothing(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(ACKNOWLEDGMENT))
    backend = FakeBackend([_ack([app_id])])

    assert _read(engine, tmp_path, microsoft, backend) == []

    assert _changes(engine, app_id) == []
    group, row = _row(client, app_id)
    assert (group, row["acknowledged_at"], row["refusal_quote"]) == ("sent", AT, None)
    spec = backend.specs[0]
    assert "acknowledgment" in spec.json_schema["properties"]["kind"]["enum"]
    assert 'Answer kind "acknowledgment"' in spec.system_prompt
    assert _mails_read(engine) == [("reply-1", "reply")]


def test_an_acknowledgment_of_a_validated_application_is_recorded_and_it_stays_validated(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = _sent(engine, "Brindille", "Data Engineer", state="validated")
    microsoft.mails.append(_mail(ACKNOWLEDGMENT))
    backend = FakeBackend([_ack([app_id])])

    assert _read(engine, tmp_path, microsoft, backend) == []

    given = json.loads(backend.specs[0].input)["applications"]
    assert [(a["id"], a["state"]) for a in given] == [(app_id, "validated")]
    application = _app(engine, app_id)
    assert application.state == "validated" and _changes(engine, app_id) == []
    assert application.acknowledged_at == STORED


@pytest.mark.parametrize("company", ["Brindille France", "Brindille en France"])
def test_a_mail_naming_the_company_without_its_country_reaches_the_agent_and_is_recorded(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, company: str
):
    app_id = _sent(engine, company, "Data Engineer")
    microsoft.mails.append(_mail(ACKNOWLEDGMENT))
    backend = FakeBackend([_ack([app_id])])

    assert _read(engine, tmp_path, microsoft, backend) == []

    assert len(backend.specs) == 1
    assert _app(engine, app_id).acknowledged_at == STORED


def test_a_mail_naming_another_company_of_the_same_country_does_not_reach_the_agent(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = _sent(engine, "Brindille France", "Data Engineer")
    microsoft.mails.append(_mail("Bonjour Jeanne, Pivoine France a bien reçu votre candidature."))
    backend = FakeBackend([])

    assert _read(engine, tmp_path, microsoft, backend) == []

    assert backend.specs == []
    assert _app(engine, app_id).acknowledged_at is None
    assert _mails_read(engine) == [("reply-1", "reply")]


@pytest.mark.parametrize("doubt", ["not sure", "two applications"])
def test_a_doubtful_acknowledgment_or_one_naming_several_applications_records_nothing(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, doubt: str
):
    app_id = _sent(engine, "Brindille", "Data Engineer")
    other = _sent(engine, "Brindille", "Analytics Engineer")
    microsoft.mails.append(_mail(ACKNOWLEDGMENT))
    named = [app_id] if doubt == "not sure" else [app_id, other]
    backend = FakeBackend([_ack(named, sure=doubt != "not sure")])

    assert _read(engine, tmp_path, microsoft, backend) == []

    for each in (app_id, other):
        application = _app(engine, each)
        assert (application.state, application.acknowledged_at) == ("sent", None)
        assert application.refusal_quote is None
    assert _mails_read(engine) == [("reply-1", "reply")]


def test_a_second_acknowledgment_keeps_the_first_date(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = _sent(engine, "Brindille", "Data Engineer")
    later = _mail(ACKNOWLEDGMENT, "reply-2")
    later.received = RECEIVED + timedelta(minutes=30)
    microsoft.mails += [_mail(ACKNOWLEDGMENT), later]
    backend = FakeBackend([_ack([app_id])] * 2)

    assert _read(engine, tmp_path, microsoft, backend) == []

    assert len(backend.specs) == 2
    assert _app(engine, app_id).acknowledged_at == STORED


def test_a_failed_model_call_leaves_the_mail_unread_and_a_retry_records_it_once(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(ACKNOWLEDGMENT))
    failed = AgentError("mail_reply", FailureKind.API_ERROR)
    backend = FakeBackend([failed, _ack([app_id])])

    errors = _read(engine, tmp_path, microsoft, backend)

    assert len(errors) == 1 and "mail_reply" in errors[0]  # the scan shows it (test_refusal_mail)
    assert _app(engine, app_id).acknowledged_at is None and _mails_read(engine) == []

    assert _read(engine, tmp_path, microsoft, backend) == []
    assert _read(engine, tmp_path, microsoft, backend) == []

    application = _app(engine, app_id)
    assert (application.state, application.acknowledged_at) == ("sent", STORED)
    assert _mails_read(engine) == [("reply-1", "reply")]
    assert len(backend.specs) == 2


class _AcknowledgesWhatItIsGiven(FakeBackend):
    """Answers each mail as a sure acknowledgment of the one application it is given."""

    def run(self, spec: AgentSpec) -> AgentResult:
        super().run(spec)
        return _ack([json.loads(spec.input)["applications"][0]["id"]])


def test_two_overlapping_runs_record_each_acknowledgment_once_and_keep_both_mails(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    brindille = _sent(engine, "Brindille", "Data Engineer")
    pivoine = _sent(engine, "Pivoine Analytics", "Data Analyst")
    microsoft.mails += [
        _mail(ACKNOWLEDGMENT, "reply-1"),
        _mail("Pivoine Analytics a bien reçu votre candidature.", "reply-2"),
    ]
    hold = threading.Event()
    backend = _AcknowledgesWhatItIsGiven([_ack([])] * 4, hold=hold)
    errors: list[list[str]] = []
    runs = [
        threading.Thread(target=lambda: errors.append(_read(engine, tmp_path, microsoft, backend)))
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
    assert sorted(_mails_read(engine)) == [("reply-1", "reply"), ("reply-2", "reply")]
    for app_id in (brindille, pivoine):
        application = _app(engine, app_id)
        assert (application.state, application.acknowledged_at) == ("sent", STORED)
