"""Fill again: a form filled again is reviewed and checked again (ADR 0003). The form_filler
agent fills it again (test_form_filler_again)."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from helpers import ScriptedBackend, offline_client
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner
from applai.app import create_app
from applai.models import Application, Offer, StateChange
from applai.watch.scan import Watch

EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
FORM = "https://jobs.lever.co/pivoine/1/apply"
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
FIELDS: list[dict[str, Any]] = [{"label": "Prénom", "type": "text", "required": True}]
PLAN = [{"field": 0, "label": "Prénom", "kind": "fill", "value": "Jeanne"}]
FIRST = [{"field": 0, "value": "Jeanne", "file": None, "unfilled": None}]
OLD_PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


@pytest.fixture
def data_dir(candidate_dir: Path) -> Path:
    return candidate_dir


def _watching(data_dir: Path, backend: ScriptedBackend) -> TestClient:
    """The app with the watch on: a form filled is reviewed with the scripted backend."""
    watch = Watch(http=offline_client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)
    return TestClient(app, base_url="http://127.0.0.1")


def _app(engine: Engine, data_dir: Path, state: str, user_id: int = 1, **more: Any) -> int:
    """A fictional Pivoine Analytics application, filled once with its screenshot: its id."""
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=user_id,
            url=f"https://jobs.example.org/pivoine/{uuid4()}",
            title="Data engineer",
            company="Pivoine Analytics",
            state="accepted",
        )
        session.add(offer)
        session.flush()
        app = Application(
            user_id=user_id,
            offer_id=offer.id,
            state=state,
            form_url=FORM,
            form_fields=FIELDS,
            filled_fields=FIRST,
            **({"fill_plan": PLAN} | more),
        )
        session.add(app)
        session.flush()
        app_id = app.id
    directory = data_dir / "applications" / str(app_id)
    directory.mkdir(parents=True)
    (directory / "filled.png").write_bytes(OLD_PNG)
    return app_id  # fmt: skip


def _changes(engine: Engine, app_id: int) -> list[StateChange]:
    with Session(engine) as session:
        changes = select(StateChange).where(StateChange.application_id == app_id)
        return list(session.scalars(changes))


def test_a_refilled_form_cannot_be_checked_before_its_review_arrives(
    data_dir: Path, engine: Engine
):
    app_id = _app(engine, data_dir, "reviewed", review_problems=None)

    with _watching(data_dir, ScriptedBackend([])) as client:
        refused = client.post(f"/api/applications/{app_id}/form-checked")
        review = client.get(f"/api/applications/{app_id}/review").json()

    assert refused.status_code == 409
    assert review["state"] == "reviewed"  # nothing moved, no label recorded
    assert _changes(engine, app_id) == []
