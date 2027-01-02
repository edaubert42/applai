"""The fictional Pivoine Analytics application as the Filling tests want it: its form fields, a
data directory with a CV file, an app on a fixed clock, and what they read of the stored plan."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from demo_profile import profile_without_cv_sources
from fastapi.testclient import TestClient
from helpers import EXTENSION_ID, offline_client
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend
from applai.app import create_app
from applai.models import AgentRun, Application, DraftAnswer, Offer
from applai.watch.scan import Watch

EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
FORM = "https://jobs.lever.co/pivoine/1/apply"
CV_BYTES = b"%PDF-1.4 fictional CV of Jeanne Dupont"
WHY = "Pourquoi Pivoine Analytics ?"
ANSWER = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
LETTER = "Votre suivi des prêts m'intéresse (bibliothèques, réseaux). J'ai bâti une prévision."
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)  # the app's clock: its scans end then


def form_field(label: str, kind: str, options: list[str] | None = None) -> dict[str, Any]:
    return {"label": label, "type": kind, "required": True, "options": options or []}


IDENTITY = [form_field("Prénom", "text"), form_field("Nom", "text"),
            form_field("E-mail", "email"), form_field("Téléphone", "phone"),
            form_field("Ville", "text"), form_field("CV", "file")]  # fmt: skip
QUESTION = form_field(WHY, "textarea")  # field 6
LETTER_FILE = form_field("Lettre de motivation", "file")  # field 7 after the question
CONTRACT = form_field("Contrat souhaité", "select", ["CDI", "CDD", "Stage"])
REMOTE = form_field("Télétravail", "radio", ["Oui", "Non"])


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    profile = profile_without_cv_sources()
    (tmp_path / "profile.yaml").write_text(f"{profile}\ncv: cv/jeanne-dupont.pdf\n")
    (tmp_path / "cv").mkdir()
    (tmp_path / "cv" / "jeanne-dupont.pdf").write_bytes(CV_BYTES)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    return tmp_path


def filling_client(data_dir: Path, *results: AgentResult) -> TestClient:
    runner = AgentRunner(FakeBackend(results))
    watch = Watch(http=offline_client(), runner=runner, ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)
    return TestClient(app, base_url="http://127.0.0.1")


def answered_application(
    engine: Engine, fields: list[dict[str, Any]], state: str = "answers_checked",
    offer_values: dict[str, Any] | None = None, **more: Any,
) -> int:  # fmt: skip
    """A fictional Pivoine Analytics application whose answers the candidate checked: its id."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      company="Pivoine Analytics", state="accepted",
                      **{"title": "Data engineer", **(offer_values or {})})  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state, form_url=FORM,
                                  form_fields=fields, **more)  # fmt: skip
        session.add(application)
        session.flush()
        run = AgentRun(user_id=1, offer_id=offer.id, application_id=application.id,
                       agent="drafting", model="claude-opus-5-5", started_at=datetime.now(UTC),
                       duration_ms=1, input_tokens=1, output_tokens=1, outcome="ok")  # fmt: skip
        session.add(run)
        session.flush()
        for index, field in enumerate(fields):
            letter = field is LETTER_FILE  # the letter was edited, the question accepted
            if field is QUESTION or letter:
                session.add(DraftAnswer(
                    user_id=1, application_id=application.id, agent_run_id=run.id,
                    kind="cover_letter" if letter else "question", field_index=index,
                    label=field["label"], sentences=[], text="Brouillon." if letter else ANSWER,
                    edited_text=LETTER if letter else None,
                    status="edited" if letter else "accepted",
                ))  # fmt: skip
        return application.id


def stored_application(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def stored_plan(engine: Engine, application_id: int) -> dict[int, tuple[str, Any]]:
    """The stored fill plan: each field's kind of action and value."""
    plan = stored_application(engine, application_id).fill_plan or []
    return {action["field"]: (action["kind"], action["value"]) for action in plan}
