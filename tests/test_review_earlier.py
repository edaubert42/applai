"""An offer from a company the candidate already applied to shows that earlier application."""

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.app import create_app
from applai.database import open_database
from applai.models import AgentRun, Application, Offer, StateChange, Triage

CARD: dict[str, Any] = {
    "tags": {"contract": {"text": "CDI", "verdict": "+"}},
    "about": "Brightlake suit les prêts des bibliothèques.",
    "mission": ["Construire les pipelines"],
    "pros": ["CDI"],
    "cons": [],
}
NOTION_YAML = """\
database_id: "11111111111111111111111111111111"
properties: {url: Lien, title: Poste, company: Entreprise, status: Statut}
sent_status: Postulé
keep_statuses: [Entretien]
"""


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = open_database(tmp_path)
    yield engine
    engine.dispose()


@pytest.fixture
def client(tmp_path: Path, engine: Engine) -> Iterator[TestClient]:
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _earlier(
    engine: Engine,
    slug: str,
    company: str,
    title: str,
    *,
    notion_status: str | None = None,
    applai_state: str | None = None,
    day: int = 1,
) -> int:
    """An offer the old workflow handled (a Notion status), or an ApplAI application."""
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url=f"https://jobs.example.org/{slug}",
            title=title,
            company=company,
            state="accepted" if applai_state else "new",
            origin="applai" if applai_state else "old_workflow",
            notion_status=notion_status,
            created_at=datetime(2026, 11, day, 8, 30),
            updated_at=datetime(2026, 11, day, 8, 30),
        )
        session.add(offer)
        session.flush()
        if applai_state:
            application = Application(user_id=1, offer_id=offer.id, state=applai_state)
            session.add(application)
            session.flush()
            session.add(
                StateChange(
                    user_id=1,
                    offer_id=offer.id,
                    application_id=application.id,
                    to_state=applai_state,
                    actor="candidate",
                    changed_at=datetime(2026, 11, day, 12, 0),
                )
            )
        return offer.id


def _to_review(engine: Engine, company: str = "Brightlake") -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url="https://jobs.example.org/new-offer",
            title="Data engineer",
            company=company,
            state="triaged",
        )
        session.add(offer)
        session.flush()
        run = AgentRun(
            user_id=1,
            offer_id=offer.id,
            agent="triage",
            model="claude-haiku-5-5",
            started_at=datetime(2026, 11, 20, 9, 0),
            duration_ms=1200,
            outcome="ok",
        )
        session.add(run)
        session.flush()
        session.add(Triage(user_id=1, offer_id=offer.id, agent_run_id=run.id, score=80, **CARD))
        return offer.id


def _earlier_application(client: TestClient) -> dict[str, Any] | None:
    [card] = client.get("/api/review", params={"view": "to_review"}).json()
    return card["earlier_application"]


def test_an_offer_of_a_company_the_old_workflow_sent_to_shows_that_application(
    engine: Engine, client: TestClient
):
    _earlier(engine, "old", "BRIGHTLAKE", "Analyste", notion_status="Candidature envoyée")
    _to_review(engine)

    assert _earlier_application(client) == {
        "company": "BRIGHTLAKE",
        "title": "Analyste",
        "status": "Candidature envoyée",
        "count": 1,
    }


def test_an_old_workflow_offer_with_another_status_gives_nothing(
    engine: Engine, client: TestClient
):
    _earlier(engine, "old", "BRIGHTLAKE", "Analyste", notion_status="À postuler")
    _earlier(engine, "no-status", "Brightlake", "Data analyst")
    _to_review(engine)

    assert _earlier_application(client) is None


def test_an_application_sent_by_applai_at_the_company_gives_it_too(
    engine: Engine, client: TestClient
):
    _earlier(engine, "sent", "Brightlake SAS", "Analyste", applai_state="sent")
    _earlier(engine, "waiting", "Brightlake", "Data steward", applai_state="validated")
    _earlier(engine, "dropped", "Brightlake", "Data scientist", applai_state="dropped")
    _to_review(engine)

    assert _earlier_application(client) == {
        "company": "Brightlake SAS",
        "title": "Analyste",
        "status": "sent",
        "count": 1,
    }


def test_with_several_the_latest_is_shown_with_their_count_and_notion_yaml_names_the_statuses(
    engine: Engine, client: TestClient, tmp_path: Path
):
    (tmp_path / "notion.yaml").write_text(NOTION_YAML)
    _earlier(engine, "a", "Brightlake", "Analyste", notion_status="Postulé", day=3)
    _earlier(engine, "b", "Brightlake", "Data steward", notion_status="Entretien", day=9)
    _earlier(engine, "c", "Brightlake", "Data scientist", applai_state="sent", day=5)
    _earlier(engine, "d", "Brightlake", "Chef de projet", notion_status="Candidature envoyée")
    _to_review(engine)

    assert _earlier_application(client) == {
        "company": "Brightlake",
        "title": "Data steward",
        "status": "Entretien",
        "count": 3,
    }


def test_another_company_gives_nothing(engine: Engine, client: TestClient):
    _earlier(engine, "old", "Brightlake Labs", "Analyste", notion_status="Candidature envoyée")
    _to_review(engine)

    assert _earlier_application(client) is None


def test_an_unreadable_notion_yaml_does_not_break_the_list(
    engine: Engine, client: TestClient, tmp_path: Path
):
    (tmp_path / "notion.yaml").write_text("database_id: [")
    _earlier(engine, "old", "Brightlake", "Analyste", notion_status="Candidature envoyée")
    _to_review(engine)

    earlier = _earlier_application(client)

    assert earlier is not None and earlier["title"] == "Analyste"


def test_nothing_is_set_aside_the_candidate_still_decides(engine: Engine, client: TestClient):
    _earlier(engine, "old", "Brightlake", "Analyste", notion_status="Candidature envoyée")
    offer_id = _to_review(engine)

    response = client.post(f"/api/offers/{offer_id}/decision", json={"decision": "interested"})

    assert response.status_code == 201
    with Session(engine) as session:
        assert session.get_one(Offer, offer_id).state == "accepted"
