"""An application the copilot sends, its pages and its autonomy levels."""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from helpers import offline_client
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.database import open_database
from applai.form import validation
from applai.models import Application, DraftAnswer, Offer
from applai.watch.scan import Watch

EXT_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"


EXT = {"Origin": f"chrome-extension://{EXT_ID}"}


NOON = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


URL = "https://jobs.example.org/brightlake/data-engineer"


WHY, ROLE = "Je suis passionnée par Brightlake.", "Data engineer chez Pivoine."


FIELDS: list[dict[str, Any]] = [
    {"label": lbl, "type": kind, "required": req, "options": []}
    for lbl, kind, req in [("Nom", "text", True), ("Ville", "text", True), ("CV", "file", True),
                           ("Pourquoi Brightlake ?", "textarea", True), ("Poste", "textarea", True),
                           ("Note", "textarea", False)]
]  # fmt: skip


FILLED = [{"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "value": "Lyon"},
          {"field": 2, "file": "CV_Jeanne_Dupont.pdf"}, {"field": 3, "value": WHY},
          {"field": 4, "value": ROLE}]  # fmt: skip


PAGE1 = [{"label": "Nom", "value": "Jeanne Dupont"}, {"label": "Ville", "value": "Lyon"},
         {"label": "CV", "value": "", "file": "CV_Jeanne_Dupont.pdf"}]  # fmt: skip


PAGE2 = [{"label": "Pourquoi Brightlake ?", "value": WHY}, {"label": "Poste", "value": ROLE}]


Env = tuple[Path, Engine, Watch, TestClient, list[int]]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    write_profile_without_cv_sources(tmp_path)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXT_ID}\n")
    written: list[int] = []

    def _record_notion(_e: Engine, _d: Path, aid: int) -> None:
        written.append(aid)

    monkeypatch.setattr(validation, "write_sent_in_background", _record_notion)
    engine = open_database(tmp_path)
    with offline_client() as http:
        watch = Watch(http=http, runner=AgentRunner(FakeBackend([])), ms_client_id=None)
        app = create_app(tmp_path, frontend_dir=tmp_path / "none", watch=watch, clock=lambda: NOON)
        with TestClient(app, base_url="http://127.0.0.1", headers=EXT) as client:
            yield tmp_path, engine, watch, client, written
    engine.dispose()


def sending_app(
    engine: Engine, state: str = "filled", *, copilot: bool = True, **kw: Any
) -> tuple[int, str]:
    url, now = f"{URL}/{uuid4()}", NOON.replace(tzinfo=None)
    with Session(engine) as session, session.begin():
        session.add(offer := Offer(user_id=1, url=url, title="Data engineer", company="Brightlake",
                                   state="accepted"))  # fmt: skip
        session.flush()
        base: dict[str, Any] = {
            "user_id": 1, "form_url": f"{URL}/apply", "form_fields": FIELDS,
            "filled_fields": FILLED if state == "filled" else None,
            "lock_tab": 812, "lock_set_at": now,
        } | ({"copilot_at": now, "copilot_tab_id": 812, "copilot_language": "fr",
              "copilot_photo": "auto"} if copilot else {})  # fmt: skip
        session.add(app := Application(offer_id=offer.id, state=state, **(base | kw)))
        session.flush()
        session.add_all(
            DraftAnswer(user_id=1, application_id=app.id, kind="question", field_index=i,
                        label=FIELDS[i]["label"], sentences=[], text=t, status=s)
            for i, t, s in [(3, WHY, "accepted"), (4, ROLE, "accepted"), (5, "", "missing")]
        )  # fmt: skip
        return app.id, url


def copilot_post(client: TestClient, app_id: int, route: str, body: Any = None, **kw: Any) -> int:
    return client.post(f"/api/browser/copilot/{app_id}/{route}", json=body, **kw).status_code


def autonomy_levels(client: TestClient) -> dict[str, tuple[int, int]]:
    return {lv["level"]: (lv["labels"], lv["corrections"])
            for lv in client.get("/api/control").json()["levels"]}  # fmt: skip


def review_of(client: TestClient, app_id: int) -> dict[str, Any]:
    return client.get(f"/api/applications/{app_id}/review").json()
