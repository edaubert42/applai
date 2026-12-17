"""The form review marks the fields Drafting answered, so the sent-application panel can list
the answers first (#760)."""

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.models import Application, Offer

FIELDS: list[dict[str, Any]] = [
    {"label": label, "type": kind, "required": True, "options": []}
    for label, kind in [("Nom et prénom", "text"), ("CV", "file"), ("Pourquoi nous ?", "textarea"),
                        ("Poste actuel", "textarea"), ("Lettre de motivation", "file")]
]  # fmt: skip
FILLED = [{"field": 0, "value": "Camille Martin"}, {"field": 1, "file": "CV_Camille_Martin.pdf"},
          {"field": 2, "value": "J'ai organisé un quai de 40 portes."},
          {"field": 3, "value": "Chef de quai"},
          {"field": 4, "file": "Lettre_Camille_Martin.pdf"}]  # fmt: skip


@pytest.fixture
def data_dir(profiled_dir: Path) -> Path:
    return profiled_dir


def _application(engine: Engine, **more: Any) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/brightlake/{uuid4()}",
                      title="Data engineer", company="Brightlake", state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        app = Application(user_id=1, offer_id=offer.id, state="sent", **more)
        session.add(app)
        session.flush()
        return app.id


def _marks(client: TestClient, application_id: int) -> list[str | None]:
    review = client.get(f"/api/applications/{application_id}/review").json()
    return [field["drafted"] for field in review["fields"]]


def test_the_review_marks_the_open_questions_and_the_letter_the_drafting_answered(
    engine: Engine, client: TestClient
):
    application_id = _application(engine, form_fields=FIELDS, filled_fields=FILLED)

    assert _marks(client, application_id) == [None, None, "question", "question", "letter"]


def test_a_form_with_no_open_question_marks_none(engine: Engine, client: TestClient):
    application_id = _application(engine, form_fields=FIELDS[:2], filled_fields=FILLED[:2])

    assert _marks(client, application_id) == [None, None]
