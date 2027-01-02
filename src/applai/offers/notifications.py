"""The offers the extension notifies the candidate of, each once: those the LinkedIn search just
found (added less than FRESH ago), in To review, triaged at the notification_min_score setting or
more. The other sources' offers are not fresh.

mark_shown() keeps in the database that one was notified: nothing clears it, so an offer read or
triaged again is not notified twice. refusal() says why « Postuler » cannot accept an offer; the
routes, and the accept itself, are applai.api.notifications's.
"""

from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from applai.models import Offer, OfferState
from applai.offers.review import Card, View, cards
from applai.watch.aside import CLOSED
from applai.watch.page.linkedin_search import SOURCE

FRESH = timedelta(hours=12)


def to_notify(
    session: Session, user_id: int, min_score: int, applied_statuses: Collection[str], now: datetime
) -> list[Card]:
    """The To review cards at min_score or more to notify the candidate of, best score first."""
    fresh = set(
        session.scalars(
            select(Offer.id).where(
                Offer.user_id == user_id,
                Offer.source == SOURCE,
                Offer.state == OfferState.TRIAGED,
                Offer.created_at > now - FRESH,
                Offer.notified_at.is_(None),
            )
        )
    )
    if not fresh:  # nearly every minute: no card is read
        return []
    found = cards(session, user_id, View.TO_REVIEW, min_score, applied_statuses)
    return [card for card in found if card.id in fresh]


def mark_shown(session: Session, user_id: int, offer_ids: Collection[int], now: datetime) -> None:
    """Keep that these offers were notified, in one statement: the first time stays, an unknown id
    is left out, and updated_at too (Offer.notion_sent_at falls back on it)."""
    session.execute(
        update(Offer)
        .where(Offer.user_id == user_id, Offer.id.in_(offer_ids), Offer.notified_at.is_(None))
        .values(notified_at=now, updated_at=Offer.updated_at)
    )


def refusal(offer: Offer) -> Literal["offer_declined", "offer_closed"] | None:
    """Why « Postuler » does not accept an offer « Intéressé » could still rescue: a notification
    may be older than the candidate's decline or the site's closing."""
    if offer.state == OfferState.DECLINED:
        return "offer_declined"
    if offer.closed_at is not None or offer.screened_rule == CLOSED:
        return "offer_closed"
    return None
