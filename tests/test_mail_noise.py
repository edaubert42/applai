"""The mails that only look like a company's reply never reach the mail_reply agent, and a stop is
heard while the replies are read, against a fake Graph and model, on a real database."""

import threading
from pathlib import Path

import pytest
from fake_microsoft import CLIENT_ID, FakeMicrosoft, Mail, signed_in_mailbox
from fake_microsoft import microsoft as microsoft  # fixture
from fastapi import FastAPI
from fastapi.testclient import TestClient
from reply_mails import (
    RECEIVED,
    acknowledgment_answer,
    mark_sent,
    read_the_replies,
    reply_mail,
    validated_application,
)
from scan_setup import scanner_of
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.models import MailRead
from applai.pipeline.scan import run_scan
from applai.watch.replies import GITHUB
from applai.watch.scan import Watch

FOOTER = "Reply to this email directly, view it on GitHub"
REPLY = "Réply"  # a fictional company whose name, folded, is the word « reply »


def _agent_read(engine: Engine) -> dict[str, bool | None]:
    with Session(engine) as session:
        return {m.message_id: m.agent_read for m in session.scalars(select(MailRead))}


def _specs_for(
    engine: Engine, tmp_path: Path, microsoft: FakeMicrosoft, company: str, path: str
) -> int:
    """How many mails reach the agent: read as new ones, or read again after the send."""
    if path == "read again":  # no application names the company yet: no agent run
        assert read_the_replies(engine, tmp_path, microsoft, FakeBackend([])) == []
    app_id = validated_application(engine, company)
    mark_sent(engine, app_id)
    backend = FakeBackend([acknowledgment_answer([app_id])] * len(microsoft.mails))
    assert read_the_replies(engine, tmp_path, microsoft, backend) == []
    return len(backend.specs)


paths = pytest.mark.parametrize("path", ["new", "read again"])


@paths
def test_a_github_notification_never_reaches_the_agent_whatever_it_names(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, path: str
):
    microsoft.mails.append(Mail("pr", GITHUB, RECEIVED, f"Brindille: the PR is ready. {FOOTER}"))

    assert _specs_for(engine, tmp_path, microsoft, "Brindille", path) == 0
    assert _agent_read(engine) == {"pr": False}


@paths
@pytest.mark.parametrize(
    ("sender", "text"),
    [
        ("no-reply@example.org", "Les soldes d'hiver commencent."),
        ("No_Reply@example.org", "Les soldes d'hiver commencent."),
        ("shop@example.org", "This is an automatic mail: please do not reply."),
        ("shop@example.org", "This is an automatic mail: please do\r\nnot  reply."),
        ("shop@example.org", "Please do\N{NO-BREAK SPACE}not\N{NO-BREAK SPACE}reply."),
        ("do-not-reply@example.org", "Les soldes d'hiver commencent."),
    ],
)
def test_no_reply_does_not_name_a_company_called_reply(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, sender: str, text: str, path: str
):
    microsoft.mails.append(Mail("ad", sender, RECEIVED, text, "Soldes"))

    assert _specs_for(engine, tmp_path, microsoft, REPLY, path) == 0
    assert _agent_read(engine) == {"ad": False}


@paths
@pytest.mark.parametrize(
    ("company", "sender", "text"),
    [
        (REPLY, "reply-careers@example.org", "Nous avons bien reçu votre candidature."),
        (REPLY, "no-reply@example.org", "Votre candidature chez Réply est bien reçue."),
        (REPLY, "no-reply@example.org", "A question? Say yes or no. Réply has your application."),
        ("Brindille", "no-reply@example.org", "Brindille a bien reçu votre candidature."),
        ("Brindille", "github@example.org", "Brindille a bien reçu votre candidature."),
    ],
)
def test_a_mail_that_names_the_company_still_reaches_the_agent(
    tmp_path: Path,
    engine: Engine,
    microsoft: FakeMicrosoft,
    company: str,
    sender: str,
    text: str,
    path: str,
):
    microsoft.mails.append(Mail("ack", sender, RECEIVED, text, "Votre candidature"))

    assert _specs_for(engine, tmp_path, microsoft, company, path) == 1
    assert _agent_read(engine) == {"ack": True}


def _two_mails_and_their_application(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, path: str
) -> int:
    signed_in_mailbox(tmp_path, microsoft)
    microsoft.mails += [reply_mail("Brindille vous répond.", f"reply-{n}") for n in (1, 2)]
    if path == "read again":
        assert read_the_replies(engine, tmp_path, microsoft, FakeBackend([])) == []
    app_id = validated_application(engine)
    mark_sent(engine, app_id)
    return app_id


@paths
def test_a_stop_ends_the_reading_after_the_current_mail_and_the_next_scan_reads_the_rest_once(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, path: str
):
    app_id = _two_mails_and_their_application(tmp_path, engine, microsoft, path)
    hold = threading.Event()
    backend = FakeBackend([acknowledgment_answer([app_id])] * 2, hold=hold)
    app: FastAPI = create_app(
        tmp_path,
        frontend_dir=tmp_path / "no-frontend",
        watch=Watch(http=microsoft.client, runner=AgentRunner(backend), ms_client_id=CLIENT_ID),
    )

    with TestClient(app, base_url="http://127.0.0.1") as client:  # a scan starts: none ran yet
        assert backend.started.wait(10)
        assert client.post("/api/scan/stop").status_code == 204
        hold.set()
        scanner_of(client).wait(10)
        stopped = client.get("/api/scan").json()
        read_by_the_stop = [id for id, read in _agent_read(engine).items() if read]
        runs_by_the_stop = len(backend.specs)
        assert client.post("/api/scan?force=true").status_code == 202
        scanner_of(client).wait(10)

    assert stopped["running"] is False and stopped["last_scan"]["errors"] == []
    assert (read_by_the_stop, runs_by_the_stop) == (["reply-1"], 1)
    assert _agent_read(engine) == {"reply-1": True, "reply-2": True}
    assert len(backend.specs) == 2


def test_a_stop_while_the_mails_to_read_again_are_listed_leaves_them_for_the_next_scan(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = _two_mails_and_their_application(tmp_path, engine, microsoft, "read again")
    backend = FakeBackend([acknowledgment_answer([app_id])] * 2)
    watch = Watch(http=microsoft.client, runner=AgentRunner(backend), ms_client_id=CLIENT_ID)
    cancel = threading.Event()
    cancel.set()

    assert run_scan(engine, tmp_path, watch, cancel=cancel).errors == []

    assert backend.specs == [] and set(_agent_read(engine).values()) == {False}
    run_scan(engine, tmp_path, watch)
    assert _agent_read(engine) == {"reply-1": True, "reply-2": True}
