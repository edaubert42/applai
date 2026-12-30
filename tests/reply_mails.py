"""The mails a sent application gets back, read by the watch against a fake Graph and model."""

import time
from datetime import timedelta
from pathlib import Path
from typing import Any

from fake_microsoft import NOW, FakeMicrosoft, Mail, signed_in_mailbox
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.models import Application, MailRead, Offer, StateChange
from applai.orchestrator import Actor, move
from applai.watch.replies import read_replies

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
PROPOSED = (
    "Bonjour Jeanne, votre candidature chez Brindille a retenu notre attention : seriez-vous"
    " disponible jeudi pour un entretien de trente minutes ?"
)

GITHUB = "notifications@github.com"


def sent_application(
    engine: Engine, company: str, title: str, state: str = "sent", offer_state: str = "new"
) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/{company}/{title}", title=title,
                      company=company, state=offer_state)  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state)
        session.add(application)
        session.flush()
        session.add(StateChange(user_id=1, offer_id=offer.id, application_id=application.id,
                                from_state="validated", to_state="sent", actor="candidate",
                                changed_at=SENT_AT.replace(tzinfo=None)))  # fmt: skip
        return application.id


def described_application(engine: Engine, company: str = "Brindille") -> int:
    """A sent application whose offer has a text, which a prep sheet and a training read."""
    id = sent_application(engine, company, "Data Engineer")
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, id).offer_id
        session.get_one(Offer, offer_id).description = "Des prévisions de livraison."
    return id


def validated_application(
    engine: Engine, company: str = "Brindille", title: str = "Data Engineer"
) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/{company}/{title}", title=title,
                      company=company)  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state="validated")
        session.add(application)
        session.flush()
        return application.id


def mark_sent(engine: Engine, app_id: int) -> None:
    with Session(engine) as session, session.begin():
        move(session, session.get_one(Application, app_id), "sent", Actor.CANDIDATE)


def reply_mail(text: str, id: str = "reply-1", subject: str = "Votre candidature") -> Mail:
    return Mail(id, "talents@example.org", RECEIVED, text, subject)


def later_mail(text: str, id: str, minutes: int = 30):
    mail = reply_mail(text, id)
    mail.received = RECEIVED + timedelta(minutes=minutes)
    return mail


# What the agent says of a mail that sets, moves or cancels no meeting.
EMPTY = dict.fromkeys(("starts", "ends", "moved_from", "time_zone", "person", "link"), "")
NO_MEETING = {"does": "none", **EMPTY}


def agent_answer(
    kind: str, applications: list[int], sure: bool = True, **meeting: str
) -> AgentResult:
    said = {"kind": kind, "applications": applications, "sure": sure, "quote": QUOTE}
    output = said | {"meeting": NO_MEETING | meeting}
    return AgentResult(output=output, usage=Usage(model="claude-haiku-5-5"))


def read_the_replies(
    engine: Engine, tmp_path: Path, microsoft: FakeMicrosoft, backend: FakeBackend
):
    return read_replies(
        engine, signed_in_mailbox(tmp_path, microsoft), AgentRunner(backend), tmp_path
    )


def application_of(engine: Engine, app_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, app_id)


def changes_after_send(engine: Engine, app_id: int) -> list[tuple[str | None, str, str]]:
    with Session(engine) as session:
        rows = session.scalars(select(StateChange).where(
            StateChange.application_id == app_id, StateChange.from_state != "validated"
        ).order_by(StateChange.id))  # fmt: skip  # those after the send sent_application records
        return [(c.from_state, c.to_state, c.actor) for c in rows]


def mail_kinds_read(engine: Engine) -> list[tuple[str, str]]:
    with Session(engine) as session:
        return [(m.message_id, m.kind) for m in session.scalars(select(MailRead))]


def board_row(client: TestClient, app_id: int) -> tuple[str, dict[str, Any]]:
    board = client.get("/api/applications").json()
    return next((g, r) for g, rows in board.items() for r in rows if r["id"] == app_id)


def rounds_of(client: TestClient, app_id: int) -> list[dict[str, Any]]:
    """The application's interview rounds, which its board row holds alike."""
    found = client.get(f"/api/applications/{app_id}/rounds").json()
    assert board_row(client, app_id)[1]["rounds"] == found
    return found


SAID = "nous avons bien reçu votre candidature au poste de Data Engineer"
AT = f"{RECEIVED:%Y-%m-%dT%H:%M:%SZ}"
STORED = RECEIVED.replace(tzinfo=None)  # as the database keeps it


def acknowledgment_answer(applications: list[int], sure: bool = True) -> AgentResult:
    answer = agent_answer("acknowledgment", applications, sure)
    return answer.model_copy(update={"output": answer.output | {"quote": SAID}})


FOLDER, FOLDER_ID = "Suivi candidatures", "job-updates-id"


def updates_settings(tmp_path: Path, folder: str = FOLDER) -> None:
    (tmp_path / "settings.yaml").write_text(f"updates_folder: {folder}\n", encoding="utf-8")


def with_updates_folder(tmp_path: Path, microsoft: FakeMicrosoft) -> None:
    updates_settings(tmp_path)
    microsoft.folders[FOLDER] = FOLDER_ID


def model_asked(backend: FakeBackend, runs: int) -> None:
    """Wait until that many runs wait for the model: none has written yet."""
    for _ in range(200):
        if len(backend.specs) == runs:
            return
        time.sleep(0.05)
    raise AssertionError(f"{len(backend.specs)} agent runs started, not {runs}")
