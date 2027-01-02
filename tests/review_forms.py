"""A form under review: its fields, its client and the sent form."""

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from helpers import ScriptedBackend, offline_client
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, Usage
from applai.app import create_app
from applai.form.review.agent import REVIEW_MODEL
from applai.models import AgentRun, Application, DraftAnswer, Offer
from applai.watch.scan import Watch

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"


FORM = "https://jobs.lever.co/pivoine/1/apply"


NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


FIELDS: list[dict[str, Any]] = [
    {"label": "Nom complet", "type": "text", "required": True, "options": []},
    {"label": "CV", "type": "file", "required": True, "options": []},
    {"label": "Pourquoi Pivoine Analytics ?", "type": "textarea", "required": True, "options": []},
    {"label": "Site web", "type": "text", "required": False, "options": []},
]


CLEAN_FILLED = [
    {"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "file": ["cv-jeanne.pdf"]},
    {"field": 2, "value": "J'ai construit la prévision des délais de 120 entrepôts."},
    {"field": 3, "value": ""},
]  # fmt: skip


def ok_reply(problems: list[dict[str, str]]) -> AgentResult:
    u = Usage(model=REVIEW_MODEL, duration_ms=120, input_tokens=400, output_tokens=60)
    return AgentResult(output={"problems": problems}, usage=u)


@pytest.fixture
def data_dir(candidate_dir: Path) -> Path:
    return candidate_dir


def form_client(data_dir: Path, *items: AgentResult | Exception) -> TestClient:
    return client_of(data_dir, ScriptedBackend(list(items)))


def client_of(data_dir: Path, backend: ScriptedBackend) -> TestClient:
    watch = Watch(http=offline_client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)
    return TestClient(app, base_url="http://127.0.0.1")


def form_application(
    engine: Engine, state: str = "filled", filled: list[dict[str, Any]] | None = None,
    title: str = "Data engineer", fields: list[dict[str, Any]] = FIELDS,
    description: str = "Pipelines Python.", contract: str | None = None,
    url: str | None = None, **more: Any,
) -> int:  # fmt: skip
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=url or f"https://jobs.example.org/pivoine/{uuid4()}",
                      title=title, company="Pivoine Analytics",
                      description=description, contract=contract, state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        app = Application(user_id=1, offer_id=offer.id, state=state, form_url=FORM,
                          form_fields=fields, filled_fields=filled, **more)  # fmt: skip
        session.add(app)
        session.flush()
        run = AgentRun(user_id=1, offer_id=offer.id, application_id=app.id, agent="drafting",
                       model="claude-opus-5-5", started_at=datetime.now(UTC), duration_ms=1,
                       input_tokens=1, output_tokens=1, outcome="ok")  # fmt: skip
        session.add(run)
        session.flush()
        ans = "J'ai construit la prévision des délais de 120 entrepôts."
        session.add(DraftAnswer(user_id=1, application_id=app.id, agent_run_id=run.id,
                                kind="question", field_index=2, label=FIELDS[2]["label"],
                                sentences=[{"text": ans, "facts": ["#F1"]}], text=ans,
                                status="accepted"))  # fmt: skip
        return app.id


OFFER_TITLE = "Stage - Portfolio Analytics & AI Intern H/F"


LETTER_FIELD: dict[str, Any] = {
    "label": "Lettre de motivation",
    "type": "file",
    "required": False,
    "options": [],
}


ATTACHED = [{"field": 1, "label": "CV", "kind": "attach", "value": "cv"},
            {"field": 4, "label": "Lettre de motivation", "kind": "attach",
             "value": "cover_letter"}]  # fmt: skip


CV_FILE, LETTER_FILE = "CV_Jeanne_Dupont.pdf", "Lettre_de_motivation_Jeanne_Dupont.pdf"


LETTER = ("Madame, Monsieur,\n\nVotre stage en analyse de portefeuille m'intéresse.\n\n"
          "Cordialement,\nJeanne Dupont")  # fmt: skip


ANSWER = "J'ai construit la prévision des délais de 120 entrepôts, avec sa CI/CD."


def with_cv_sources(data_dir: Path) -> None:
    """The demo profile with its CV sources: Filling attaches the CV tailoring adapts."""
    shutil.copy(DEMO_DIR / "profile.yaml", data_dir / "profile.yaml")
    shutil.copytree(DEMO_DIR / "cv", data_dir / "cv")


def sent_form(
    engine: Engine, headline: str | None = None, letter: str = LETTER, answer: str = ANSWER,
    site: str = "", title: str = OFFER_TITLE, description: str = "Pipelines Python.",
    contract: str | None = None, url: str | None = None,
) -> int:  # fmt: skip
    """A filled application of OFFER_TITLE whose plan attached the CV and the letter."""
    filled = [{"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "file": CV_FILE},
              {"field": 2, "value": answer}, {"field": 3, "value": site},
              {"field": 4, "file": LETTER_FILE}]  # fmt: skip
    app_id = form_application(engine, filled=filled, title=title, fields=[*FIELDS, LETTER_FIELD],
                          fill_plan=ATTACHED, cv_headline=headline, description=description,
                          contract=contract, url=url)  # fmt: skip
    with Session(engine) as session, session.begin():
        question = session.scalars(select(DraftAnswer).filter_by(application_id=app_id)).one()
        question.edited_text = answer
        session.add(DraftAnswer(user_id=1, application_id=app_id,
                                agent_run_id=question.agent_run_id, kind="cover_letter",
                                field_index=4, label=LETTER_FIELD["label"],
                                sentences=[{"text": letter, "facts": ["#F1"]}], text=letter,
                                status="accepted"))  # fmt: skip
    return app_id
