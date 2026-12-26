"""Where one offer stands on the To review screen, for the link that opens its card."""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from review_decisions import reviewed_offer
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.models import Label, Offer, StateChange
from applai.settings import DEFAULT_REVIEW_MIN_SCORE


@pytest.mark.parametrize(
    ("state", "score", "rule", "closed", "place"),
    [
        ("triaged", DEFAULT_REVIEW_MIN_SCORE, None, False, "to_review"),
        ("later", 82, None, False, "later"),
        ("accepted", 82, None, False, "accepted"),
        ("declined", 82, None, False, "declined"),
        ("triaged", DEFAULT_REVIEW_MIN_SCORE - 1, None, False, "set_aside"),
        ("screened_out", None, "contract", False, "set_aside"),
        ("screened_out", None, "closed", False, "closed"),
        ("accepted", 82, None, True, "closed"),
        ("new", None, None, False, "not_triaged"),
        ("described", None, None, False, "not_triaged"),
    ],
)
def test_an_offers_place_says_why_it_waits_or_not(
    engine: Engine,
    client: TestClient,
    state: str,
    score: int | None,
    rule: str | None,
    closed: bool,
    place: str,
):
    offer_id = reviewed_offer(engine, "data-engineer", state, score=score, rule=rule)
    if closed:
        with Session(engine) as session, session.begin():
            session.get_one(Offer, offer_id).closed_at = datetime(2026, 11, 2)

    assert client.get(f"/api/offers/{offer_id}/place").json() == {"place": place}


def test_asking_for_an_offers_place_records_nothing(engine: Engine, client: TestClient):
    offer_id = reviewed_offer(engine, "data-engineer", "triaged", score=82)
    with Session(engine) as session:
        changes = session.scalar(select(func.count()).select_from(StateChange))

    client.get(f"/api/offers/{offer_id}/place")

    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(Label)) == 0
        assert session.scalar(select(func.count()).select_from(StateChange)) == changes
        assert session.get_one(Offer, offer_id).state == "triaged"


def test_an_unknown_offer_or_another_candidates_has_no_place(engine: Engine, client: TestClient):
    other = reviewed_offer(engine, "data-engineer", "triaged", score=82, user_id=2)

    for offer_id in (other, other + 1):
        assert client.get(f"/api/offers/{offer_id}/place").status_code == 404
