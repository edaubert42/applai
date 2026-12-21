"""A tab the copilot asks about, and the answer that accepts it."""

from typing import Any

from chrome_reading import EXTENSION
from code_filling import TAB, URL
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.models import Application, Offer

FRENCH = "<p>Northwind relie les entrepôts de ses clients et cherche un ingénieur données.</p>"


def northwind_offer(engine: Engine, url: str = URL, description: str = FRENCH) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url=url,
            title="Data engineer",
            company="Northwind",
            description=description,
            state="later",
        )
        session.add(offer)
        session.flush()
        return offer.id


def accept_offer(
    client: TestClient, engine: Engine, decision: str = "interested", **offer: Any
) -> int:
    """The candidate accepts a fictional Northwind offer on the To review screen: its
    application's id."""
    offer_id = northwind_offer(engine, **offer)
    decided = client.post(f"/api/offers/{offer_id}/decision", json={"decision": decision})
    assert decided.status_code == 201, decided.text
    with Session(engine) as session, session.begin():
        return session.query(Application.id).filter_by(offer_id=offer_id).one()[0]


def post_tab(client: TestClient, aid: int, tab: int = TAB) -> Any:
    return client.post(
        f"/api/browser/code-fills/{aid}/tab", json={"tab_id": tab}, headers=EXTENSION
    )
