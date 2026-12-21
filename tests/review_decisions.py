"""An offer under review and the decision taken on it."""

from datetime import datetime
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.models import AgentRun, Offer, Triage

CARD: dict[str, Any] = {
    "tags": {
        "location": {"text": "Paris 11e", "verdict": "+"},
        "work_mode": {"text": "Hybride", "verdict": "+"},
        "contract": {"text": "CDI", "verdict": "+"},
        "experience": {"text": "3 ans", "verdict": "+"},
        "salary": None,
    },
    "about": "Pivoine Analytics aide les réseaux de bibliothèques à suivre leurs prêts.",
    "mission": ["Construire les pipelines de données", "Écrire du Python et du SQL"],
    "pros": [{"text": "Data engineering au cœur du poste", "topic": "job"}],
    "cons": [{"text": "Taille de l'équipe inconnue", "verdict": "?", "topic": "job"}],
}


LOGO = "pivoine-analytics.png"


def reviewed_offer(
    engine: Engine,
    slug: str,
    state: str,
    score: int | None = None,
    rule: str | None = None,
    day: int = 1,
    user_id: int = 1,
    source: str | None = None,
    title: str | None = None,
    contract: str | None = None,
    logo: str | None = LOGO,
) -> int:
    """Store an offer of the fictional Pivoine Analytics, with a Triage card if it has a score."""
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=user_id,
            url=f"https://jobs.example.org/pivoine-analytics/{slug}",
            title=title or slug.replace("-", " ").capitalize(),
            contract=contract,
            company="Pivoine Analytics",
            state=state,
            screened_rule=rule,
            logo=logo,
            source=source,
            created_at=datetime(2026, 11, day, 8, 30),
        )
        session.add(offer)
        session.flush()
        if score is not None:
            run = AgentRun(
                user_id=user_id,
                offer_id=offer.id,
                agent="triage",
                model="claude-haiku-5-5",
                started_at=datetime(2026, 11, day, 9, 0),
                duration_ms=1200,
                outcome="ok",
            )
            session.add(run)
            session.flush()
            session.add(
                Triage(user_id=user_id, offer_id=offer.id, agent_run_id=run.id, score=score, **CARD)
            )
        return offer.id


def decide_offer(client: TestClient, offer_id: int, decision: str, **body: Any):
    return client.post(f"/api/offers/{offer_id}/decision", json={"decision": decision, **body})
