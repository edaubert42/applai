"""Fill again: a form filled again is reviewed and checked again (ADR 0003); the extension's tab
brought forward is refused unless asked. The form_filler agent fills it again
(test_form_filler_again)."""

from collections import deque
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, AgentSpec
from applai.app import create_app
from applai.database import open_database
from applai.models import Application, Offer, StateChange
from applai.scan import Watch

EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
FORM = "https://jobs.lever.co/pivoine/1/apply"
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
FIELDS: list[dict[str, Any]] = [{"label": "Prénom", "type": "text", "required": True}]
PLAN = [{"field": 0, "label": "Prénom", "kind": "fill", "value": "Jeanne"}]
FIRST = [{"field": 0, "value": "Jeanne", "file": None, "unfilled": None}]
OLD_PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


class _ScriptedBackend:
    """Review's model calls: each item is a result, or the error it raises."""

    def __init__(self, items: list[AgentResult | Exception]) -> None:
        self._items: deque[AgentResult | Exception] = deque(items)
        self.specs: list[AgentSpec] = []

    def run(self, spec: AgentSpec) -> AgentResult:
        self.specs.append(spec)
        item = self._items.popleft()
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_profile_without_cv_sources(tmp_path)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    eng = open_database(data_dir)
    yield eng
    eng.dispose()


@pytest.fixture
def client(data_dir: Path, engine: Engine) -> Iterator[TestClient]:
    app = create_app(data_dir, frontend_dir=data_dir / "none", clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client


def _watching(data_dir: Path, backend: _ScriptedBackend) -> TestClient:
    """The app with the watch on: a form filled is reviewed with the scripted backend."""
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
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


def test_a_tab_cannot_be_brought_forward_without_an_ask_or_for_another_candidate_or_origin(
    data_dir: Path, engine: Engine, client: TestClient
):
    unasked = _app(engine, data_dir, "validated")
    foreign = _app(engine, data_dir, "validated", user_id=2)

    answers = [client.post(f"/api/browser/fills/{i}/brought-forward", headers=EXTENSION)
               for i in (unasked, foreign, 999)]  # fmt: skip
    web = client.post(f"/api/browser/fills/{unasked}/brought-forward",
                      headers={"Origin": "https://evil.example"})  # fmt: skip

    assert [a.status_code for a in answers] == [409, 404, 404]
    assert web.status_code == 403


def test_a_refilled_form_cannot_be_checked_before_its_review_arrives(
    data_dir: Path, engine: Engine
):
    app_id = _app(engine, data_dir, "reviewed", review_problems=None)

    with _watching(data_dir, _ScriptedBackend([])) as client:
        refused = client.post(f"/api/applications/{app_id}/form-checked")
        review = client.get(f"/api/applications/{app_id}/review").json()

    assert refused.status_code == 409
    assert review["state"] == "reviewed"  # nothing moved, no label recorded
    assert _changes(engine, app_id) == []
