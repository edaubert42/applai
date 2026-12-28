"""What the side panel shows on an accepted offer's page before copilot takes its application
(#1450): the offer as Triage's card has it and where its form stands, and the page « Postuler »
opens. In the real app on a real database."""

from datetime import datetime
from typing import Any

import pytest
from chrome_reading import EXTENSION
from code_filling import engine as engine  # fixture
from fastapi.testclient import TestClient
from review_decisions import CARD, reviewed_offer
from sqlalchemy import Engine, text, update
from sqlalchemy.orm import Session

from applai.models import Application, Offer

NOW = datetime(2026, 11, 1, 9)
PAGE = "https://www.linkedin.com/jobs/view/4100000012"


def _accepted(engine: Engine, client: TestClient, score: int | None = 82, **changes: Any) -> Any:
    """An offer accepted with « Postuler », then changed: applAI's answer to a second click."""
    offer_id = reviewed_offer(engine, "ai-engineer", "triaged" if score else "later", score)
    with Session(engine) as session, session.begin():
        offer = session.get_one(Offer, offer_id)
        offer.url, offer.location = PAGE, "Paris 11e"
    _postuler(client, offer_id)
    with Session(engine) as session, session.begin():
        session.get_one(Offer, offer_id).closed_at = changes.pop("closed_at", None)
        state = {"state": changes.pop("state", "created")}
        session.execute(text("UPDATE applications SET state = :state"), state)
        session.execute(update(Application).values({"tab_asked_at": NOW} | changes))
    return _postuler(client, offer_id)


def _postuler(client: TestClient, offer_id: int) -> Any:
    answer = client.post(f"/api/browser/notifications/{offer_id}/accept", headers=EXTENSION)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _status(client: TestClient, url: str = PAGE) -> Any:
    return client.get("/api/browser/copilot", params={"url": url}, headers=EXTENSION)


def test_the_offer_is_shown_as_its_triage_card_has_it_at_its_page_s_url_and_no_other(
    engine: Engine, client: TestClient
):
    accepted = _accepted(engine, client)

    status = _status(client, f"{PAGE}/?trk=alerte").json()

    assert accepted["offer_url"] == PAGE
    assert (status["application_id"], status["location"]) == (
        accepted["application_id"],
        "Paris 11e",
    )
    names = {"title": "Ai engineer", "company": "Pivoine Analytics"}
    points = {name: CARD[name] for name in ("mission", "pros", "cons")}
    assert status["offer"] == {**names, "score": 82, **points, "form": "looked_for"}
    assert _status(client, f"{PAGE}3").status_code == 404  # another offer of the site


def test_an_offer_with_no_triage_card_gives_its_title_and_company_only(
    engine: Engine, client: TestClient
):
    _accepted(engine, client, score=None)

    names = {"title": "Ai engineer", "company": "Pivoine Analytics"}
    empty: dict[str, Any] = {"score": None, "mission": [], "pros": [], "cons": []}
    assert _status(client).json()["offer"] == {**names, **empty, "form": "looked_for"}


@pytest.mark.parametrize(
    ("changes", "form"),
    [
        ({"form_url_error": "linkedin_waiting"}, "looked_for"),
        ({"form_url_error": "page_http:404"}, "not_found"),
        ({"form_url_error": "page_http:404", "tab_asked_at": None}, "prepared"),  # an agent looks
        ({"form_url_error": "linkedin_waiting", "closed_at": NOW}, "closed"),
        ({"form_url_error": "page_http:404", "closed_at": NOW}, "closed"),
        ({"form_url": "https://jobs.lever.co/pivoine/1/apply"}, "opening"),
        ({"form_url": "https://jobs.lever.co/pivoine/1/apply", "closed_at": NOW}, "opening"),
        ({"form_url_error": "linkedin_no_link"}, "opening"),  # Easy Apply, on the offer's page
        ({"form_url": "https://jobs.lever.co/pivoine/1/apply", "tab_asked_at": None}, "prepared"),
        ({"state": "drafted"}, "prepared"),
        ({"form_agent_error": "timeout", "tab_asked_at": None}, "looked_for"),
        ({"form_url_error": "x", "tab_asked_at": None, "form_agent_error": "x"}, "failed"),
        ({"state": "form_captured", "draft_error": "timeout"}, "failed"),
        ({"state": "drafted", "fill_error": "timeout"}, "failed"),
    ],
)
def test_where_its_form_stands(
    engine: Engine, client: TestClient, changes: dict[str, Any], form: str
):
    accepted = _accepted(engine, client, **changes)

    assert _status(client).json()["offer"]["form"] == form
    assert accepted["offer_url"] == PAGE


@pytest.mark.parametrize(
    "changes",
    [
        {"copilot_at": NOW, "copilot_tab_id": 7, "copilot_language": "fr", "copilot_photo": "auto"},
        {"copilot_at": NOW, "copilot_language": "fr", "copilot_photo": "auto"},  # its tab closed
        {"by_hand_at": NOW},
        {"state": "sent"},
        {"state": "refused"},
        {"state": "dropped"},
    ],
    ids=["copilot", "copilot-tab-closed", "by-hand", "sent", "refused", "dropped"],
)
def test_an_application_taken_or_ended_shows_no_offer_and_opens_no_page(
    engine: Engine, client: TestClient, changes: dict[str, Any]
):
    accepted = _accepted(engine, client, **changes)

    assert (_status(client).json()["offer"], accepted["offer_url"]) == (None, None)
