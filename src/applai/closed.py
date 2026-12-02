"""The offers the site has closed leave the review: each waiting offer's page is read once a day.

check_closed() reads, over HTTP and without Triage, the page of each triaged or later offer
and of each offer whose application is not yet sent or dropped. A page that ended or says it is
closed (details.Details.closed), or that answers HTTP 404 or 410, sets a triaged or later offer
aside with rule `closed`. An accepted offer keeps its state, and so does its application:
offer.closed_at says the site closed it, and the application's card says so. A page that fails
records its error on the offer, which is read again at the next scan; a good read clears it.
LinkedIn's offers and those of the extension's sites are skipped (details.on_linkedin,
details.read_by_extension), as are the old workflow's.
"""

from datetime import datetime, timedelta

import httpx2
from sqlalchemy import Engine, and_, or_, select
from sqlalchemy.orm import Session

from applai.details import PageError, offer_removed, on_linkedin, read_by_extension, read_details
from applai.models import LOCAL_USER_ID, Application, Offer, OfferOrigin, OfferState
from applai.orchestrator import ApplicationState, TransitionError
from applai.screening import CLOSED, set_aside

CHECK_EVERY = timedelta(hours=24)
_WAITING = (OfferState.TRIAGED, OfferState.LATER)
_ENDED = (ApplicationState.SENT, ApplicationState.DROPPED)


def check_closed(
    engine: Engine, http: httpx2.Client, now: datetime, user_id: int = LOCAL_USER_ID
) -> list[str]:
    """Read the waiting offers' pages not read for 24 hours; now is naive, in UTC.

    Returns one error per page that failed, "Offer <id>: its page was not read: <error>."
    """
    errors: list[str] = []
    for offer_id in _due(engine, now, user_id):
        with Session(engine) as session:
            offer = session.get_one(Offer, offer_id)
            try:
                if _read(session, offer, http, now):
                    set_closed(session, offer, now)
            except PageError as error:  # recorded on the offer: committed below
                errors.append(f"Offer {offer_id}: its page was not read: {error}.")
            except TransitionError as error:  # the candidate decided first: read again next time
                session.rollback()
                errors.append(f"Offer {offer_id}: {error}")
            session.commit()
    return errors


def set_closed(session: Session, offer: Offer, now: datetime) -> None:
    """Record that the site closed the offer; a waiting one is set aside. Does not commit."""
    offer.closed_at = now
    if offer.state in _WAITING:
        set_aside(session, offer, CLOSED)


def _read(session: Session, offer: Offer, http: httpx2.Client, now: datetime) -> bool:
    """Whether the offer's page says it is closed; records the read, or why it failed."""
    try:
        details = read_details(http, offer.url)
    except PageError as error:
        if offer_removed(str(error)):  # the site took it down
            offer.detail_error, offer.closed_checked_at = None, now
            return True
        offer.detail_error = str(error)
        offer.detail_failed_at = now
        raise
    offer.detail_error, offer.closed_checked_at = None, now
    return details.closed


def _due(engine: Engine, now: datetime, user_id: int) -> list[int]:
    """The ids of the offers to read: waiting, or accepted with an application not ended."""
    unended = select(Application.offer_id).where(Application.state.not_in(_ENDED))
    checked = or_(Offer.closed_checked_at.is_(None), Offer.closed_checked_at <= now - CHECK_EVERY)
    with Session(engine) as session:
        offers = session.execute(
            select(Offer.id, Offer.url)
            .where(
                Offer.user_id == user_id,
                Offer.origin != OfferOrigin.OLD_WORKFLOW,
                Offer.closed_at.is_(None),
                checked,
                or_(
                    Offer.state.in_(_WAITING),
                    and_(Offer.state == OfferState.ACCEPTED, Offer.id.in_(unended)),
                ),
            )
            .order_by(Offer.id)
        )
        return [id for id, url in offers if not (on_linkedin(url) or read_by_extension(url))]
