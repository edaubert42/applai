"""The app and data directory of the final validation, and the states it reads."""

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from demo_profile import profile_without_cv_sources
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.models import Application, Label, Offer, StateChange

FORM = "https://jobs.example.org/pivoine/1/apply"


CV_BYTES = b"%PDF-1.4 fictional CV of Jeanne Dupont"


FIELDS: list[dict[str, Any]] = [
    {"label": "Nom complet", "type": "text", "required": True, "options": []},
    {"label": "CV", "type": "file", "required": True, "options": []},
    {"label": "Pourquoi Pivoine Analytics ?", "type": "textarea", "required": True, "options": []},
    {"label": "Lettre de motivation", "type": "file", "required": False, "options": []},
    {"label": "Site web", "type": "text", "required": False, "options": []},
]


FILLED: list[dict[str, Any]] = [
    {"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "file": "jeanne-dupont.pdf"},
    {"field": 2, "value": "J'ai construit la prévision des délais de 120 entrepôts."},
    {"field": 3, "file": "cover_letter.pdf"}, {"field": 4, "value": ""},
]  # fmt: skip


PLAN: list[dict[str, Any]] = [
    {"field": 0, "label": "Nom complet", "kind": "fill", "value": "Jeanne Dupont"},
    {"field": 1, "label": "CV", "kind": "attach", "value": "cv"},
    {"field": 2, "label": "Pourquoi Pivoine Analytics ?", "kind": "fill", "value": "Réponse."},
    {"field": 3, "label": "Lettre de motivation", "kind": "attach", "value": "cover_letter"},
]


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    profile = profile_without_cv_sources()
    (tmp_path / "profile.yaml").write_text(f"{profile}\ncv: cv/jeanne-dupont.pdf\n")
    (tmp_path / "cv").mkdir()
    (tmp_path / "cv" / "jeanne-dupont.pdf").write_bytes(CV_BYTES)
    return tmp_path


def validation_app(
    engine: Engine, state: str = "reviewed", user_id: int = 1,
    url: str | None = None, form_url: str | None = FORM,
    fill_plan: list[dict[str, Any]] | None = PLAN,
) -> int:  # fmt: skip
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=user_id, url=url or f"https://jobs.example.org/pivoine/{uuid4()}",
            title="Data engineer", company="Pivoine Analytics", state="accepted",
        )  # fmt: skip
        session.add(offer)
        session.flush()
        app = Application(
            user_id=user_id, offer_id=offer.id, state=state, form_url=form_url,
            form_fields=FIELDS, fill_plan=fill_plan, filled_fields=FILLED, review_problems=[],
        )  # fmt: skip
        session.add(app)
        session.flush()
        return app.id


def state_and_labels(engine: Engine, app_id: int) -> tuple[str, list[StateChange], list[Label]]:
    with Session(engine) as session:
        app = session.get_one(Application, app_id)
        q_chg = select(StateChange).where(StateChange.application_id == app_id)
        q_lbl = select(Label).where(Label.application_id == app_id)
        return (
            app.state,
            list(session.scalars(q_chg.order_by(StateChange.id))),
            list(session.scalars(q_lbl.order_by(Label.id))),
        )
