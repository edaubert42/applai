"""The offers the candidate already applied to: one sent by applAI, or one of the old workflow's
with a Notion status in applied_statuses (applai.watch.notion.applied_statuses). Shown on a card
(offers.review) and in the extension's window (applai.apply.copilot.preview), and, for the same
title at the same company, a reason to screen a new offer out (applai.offers.screening). An
application started and not sent is only said, in the offer's notification (started_title)."""

import re
from collections.abc import Callable, Collection
from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from applai.models import Application, Offer, OfferOrigin, StateChange
from applai.orchestrator import ENDED_STATES, SENT_STATES, ApplicationState
from applai.watch.mail import title_words
from applai.watch.match.offer import company_names

_PARENTHESISED = re.compile(r"\([^)]*\)")

# By offer id: (when, offer id, offer, status); an old workflow offer has no application.
type Earlier = dict[int, tuple[datetime, int, Offer, str]]


def earlier_offers(session: Session, user_id: int, applied_statuses: Collection[str]) -> Earlier:
    last_change = (
        select(StateChange.application_id, func.max(StateChange.changed_at).label("at"))
        .group_by(StateChange.application_id)
        .subquery()
    )
    sent = session.execute(
        select(Offer, func.coalesce(last_change.c.at, Application.created_at))
        .options(defer(Offer.description))
        .join(Application, Application.offer_id == Offer.id)
        .outerjoin(last_change, last_change.c.application_id == Application.id)
        .where(Application.user_id == user_id, Application.state.in_(SENT_STATES))
    )
    old_workflow = session.scalars(
        select(Offer)
        .options(defer(Offer.description))
        .where(
            Offer.user_id == user_id,
            Offer.origin == OfferOrigin.OLD_WORKFLOW,
            Offer.notion_status.in_(applied_statuses),
        )
    )
    earlier: Earlier = {
        offer.id: (changed_at, offer.id, offer, str(ApplicationState.SENT))
        for offer, changed_at in sent
    }
    for offer in old_workflow:
        entry = (offer.notion_sent_at, offer.id, offer, offer.notion_status or "")
        earlier.setdefault(offer.id, entry)
    return earlier


class EarlierApplication(BaseModel):
    """The latest application at the offer's company: its offer's title and company, its
    status (sent, or the old workflow's Notion status as written), and how many there are."""

    company: str
    title: str
    status: str
    count: int


def earlier_finder(
    session: Session, user_id: int, applied_statuses: Collection[str]
) -> Callable[[str | None, int | None], EarlierApplication | None]:
    """What finds the earlier applications at a company (company_names), the offer offer_id
    itself left out (None: an offer applAI does not know). Reads them once for all its calls."""
    earlier = earlier_offers(session, user_id, applied_statuses)
    by_name: dict[str, list[tuple[datetime, int, Offer, str]]] = {}
    for entry in earlier.values():
        for name in company_names(entry[2].company):
            by_name.setdefault(name, []).append(entry)

    def find(company: str | None, offer_id: int | None) -> EarlierApplication | None:
        mine = company_names(company or "")
        same: dict[int, tuple[datetime, int, Offer, str]] = {}
        for name in mine:
            for entry in by_name.get(name, ()):
                if entry[1] != offer_id:
                    same[entry[1]] = entry
        if not same:
            return None
        _, _, offer, status = max(same.values(), key=lambda entry: entry[:2])
        return EarlierApplication(
            company=offer.company, title=offer.title, status=status, count=len(same)
        )

    return find


def folded_title(title: str) -> str:
    """A title without case, accents, punctuation, gender mark nor parenthesised part."""
    return title_words(_PARENTHESISED.sub(" ", title))


def already_applied(session: Session, offer: Offer, applied_statuses: Collection[str]) -> bool:
    """Whether the candidate applied to an offer with the same title at the same company
    (company_names, folded_title), whatever its site."""
    mine, title = company_names(offer.company), folded_title(offer.title)
    if not (mine and title):
        return False
    earlier = earlier_offers(session, offer.user_id, applied_statuses)
    return any(
        mine & company_names(known.company) and folded_title(known.title) == title
        for _, offer_id, known, _ in earlier.values()
        if offer_id != offer.id
    )


def started_title(session: Session, user_id: int, company: str, title: str) -> str | None:
    """The title of the latest application neither sent nor dropped for the same title at the
    same company, compared as already_applied does."""
    mine, folded = company_names(company), folded_title(title)
    if not (mine and folded):
        return None
    started = session.execute(
        select(Offer.company, Offer.title)
        .join(Application, Application.offer_id == Offer.id)
        .where(Application.user_id == user_id, Application.state.not_in(ENDED_STATES))
        .order_by(Application.id.desc())
    )
    return next(
        (
            known
            for known_company, known in started
            if mine & company_names(known_company) and folded_title(known) == folded
        ),
        None,
    )
