# pyright: reportUnusedFunction=false
"""A fictional Pivoine Analytics application drafted by a mocked Opus, as the answers gate and the
writing rules tests read it: the application, its drafted answers and the app that serves them."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from helpers import offline_client
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.models import Application, Offer
from applai.profile import load_profile
from applai.texts.draft.agent import DRAFTING_MODEL
from applai.texts.draft.judge import JUDGE_MODEL
from applai.texts.drafting import draft_application
from applai.watch.scan import Watch

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
WHY = "Pourquoi Pivoine Analytics ?"
PROJECT = "Votre projet le plus marquant ?"
FIELDS: list[dict[str, Any]] = [
    {"label": label, "type": "textarea", "required": True, "options": []}
    for label in (WHY, PROJECT)
]
SIX_YEARS = "Je suis data engineer depuis six ans."
FORECAST = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
REDRAFTED = "J'ai bâti une prévision utilisée par 120 entrepôts."


def _result(answers: dict[str, list[dict[str, Any]]]) -> AgentResult:
    usage = Usage(model=DRAFTING_MODEL, duration_ms=9000, input_tokens=4000, output_tokens=600)
    return AgentResult(output={"answers": answers}, usage=usage)


DRAFTED = _result({"0": [{"text": f"{SIX_YEARS} (#F1)", "facts": ["F1"]}],
                   "1": [{"text": SIX_YEARS, "facts": ["F1"]}]})  # fmt: skip
REDRAFT = _result({"1": [{"text": REDRAFTED, "facts": ["F3"]}]})


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_profile_without_cv_sources(tmp_path)
    return tmp_path


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend([REDRAFT])


@pytest.fixture
def client(data_dir: Path, engine: Engine, backend: FakeBackend) -> Iterator[TestClient]:
    watch = Watch(http=offline_client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _drafted(engine: Engine, fields: list[dict[str, Any]] = FIELDS) -> tuple[int, list[int]]:
    """A fictional Pivoine Analytics application drafted by a mocked Opus: its id, its answers'."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer", company="Pivoine Analytics",
                      state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state="form_captured",
                                  form_fields=fields)  # fmt: skip
        session.add(application)
        session.flush()
        application_id = application.id
    runner = AgentRunner(FakeBackend([DRAFTED]))
    rows = draft_application(runner, engine, application_id, load_profile(DEMO_DIR))
    return application_id, [row.id for row in rows]


def _supported(count: int = 1) -> AgentResult:
    usage = Usage(model=JUDGE_MODEL, duration_ms=1000, input_tokens=500, output_tokens=50)
    verdicts = [{"supported": True, "reason": None}] * count
    return AgentResult(output={"verdicts": verdicts}, usage=usage)


def _form_captured(engine: Engine, company: str = "Brindille Logistique") -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer", company=company, state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        app = Application(user_id=1, offer_id=offer.id, state="form_captured", form_fields=FIELDS)
        session.add(app)
        session.flush()
        return app.id
