"""A form to fast-apply, its plan, and the client that applies it, for the gate tests."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from demo_cv import FRENCH, demo_cv_sources
from demo_profile import profile_without_cv_sources
from fastapi.testclient import TestClient
from helpers import EXTENSION_ID
from pivoine_filling import ANSWER, FORM, IDENTITY, NOON, QUESTION
from pivoine_filling import data_dir as data_dir
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import Application, Offer, StateChange
from applai.watch.scan import Watch

FIELDS = [*IDENTITY, QUESTION]  # the question is field 6


FILLED = [*({"field": i, "value": "Jeanne"} for i in range(5)),
          {"field": 5, "file": ["CV_Jeanne_Dupont.pdf"]},
          {"field": 6, "value": ANSWER}]  # fmt: skip


PLAN = [{"field": 0, "label": "Prénom", "kind": "fill", "value": "Jeanne"}]


def result(output: dict[str, Any]) -> AgentResult:
    usage = Usage(model="claude-opus-5-5", duration_ms=1, input_tokens=1, output_tokens=1)
    return AgentResult(output=output, usage=usage)


SUPPORTED = result({"verdicts": [{"supported": True, "reason": None}]})


CLEAN = result({"problems": []})


@pytest.fixture
def cv_dir(tmp_path: Path) -> Iterator[tuple[Path, Engine]]:
    """The demo profile with its French CV source and photo rule: CV tailoring runs."""
    directory = tmp_path / "tailoring"
    directory.mkdir()
    rule = "cv_photo_rule: Une photo pour les entreprises françaises, sinon aucune.\n"
    (directory / "profile.yaml").write_text(f"{profile_without_cv_sources()}\n{rule}")
    (directory / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    demo_cv_sources(directory, "fr")
    engine = open_database(directory)
    yield directory, engine
    engine.dispose()


def fast_applying(engine: Engine, state: str = "created", **values: Any) -> int:
    """An application of the fictional Pivoine Analytics with fast apply on, put in state."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer", company="Pivoine Analytics", description=FRENCH,
                      contract="CDI", state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state, form_url=FORM,
                                  fast_apply_at=datetime(2026, 11, 20, 9, 0), **values)  # fmt: skip
        session.add(application)
        session.flush()
        return application.id


@contextmanager
def fast_apply_client(data_dir: Path, *results: AgentResult) -> Generator[TestClient]:
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(FakeBackend(results)), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def application_of(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def moves(engine: Engine, application_id: int) -> list[tuple[str | None, str, str]]:
    with Session(engine) as session:
        query = select(StateChange).where(StateChange.application_id == application_id)
        return [(c.from_state, c.to_state, c.actor)
                for c in session.scalars(query.order_by(StateChange.id))]  # fmt: skip
