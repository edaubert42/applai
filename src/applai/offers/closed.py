"""The offers the site has closed leave the review: each waiting offer's page is read once a day.

check_closed() reads, over HTTP and without Triage, the page of each triaged or later offer
and of each offer whose application is not yet sent or dropped. A page that ended or says it is
closed (page.content.Details.closed), or that answers HTTP 404 or 410, sets a triaged or later offer
aside with rule `closed`. An accepted offer keeps its state, and so does its application:
offer.closed_at says the site closed it, and the application's card says so. A page that fails
records its error on the offer, which is read again at the next scan; a good read clears it.
LinkedIn's offers and those of the extension's sites are skipped (details.on_linkedin,
details.read_by_extension), as are the old workflow's: the extension reads their pages, which
due_in_browser() lists once a day, and read_in_browser() and failed_in_browser() record what it
sends back as check_closed records a page read over HTTP. A page that answers check_closed 403 is
no failure of the scan: it is left to the extension the same way (details.read_in_tab), and stays
so until Chrome answers.
"""

from datetime import datetime, timedelta

import httpx2
from sqlalchemy import Engine, and_, or_, select
from sqlalchemy.orm import Session

from applai.models import LOCAL_USER_ID, Application, Offer, OfferOrigin, OfferState
from applai.orchestrator import ENDED_STATES, TransitionError
from applai.watch.aside import CLOSED, set_aside
from applai.watch.details import (
    PageError,
    api_failed,
    lesjeudis_api_url,
    offer_removed,
    on_linkedin,
    read_by_extension,
    read_details,
    read_html,
    read_in_tab,
)

CHECK_EVERY = timedelta(hours=24)
_WAITING = (OfferState.TRIAGED, OfferState.LATER)


def check_closed(
    engine: Engine, http: httpx2.Client, now: datetime, user_id: int = LOCAL_USER_ID
) -> list[str]:
    """Read the waiting offers' pages not read for 24 hours; now is naive, in UTC.

    Returns one error per page that failed, "Offer <id>: its page was not read: <error>."
    """
    errors: list[str] = []
    with Session(engine) as session:
        due = [o.id for o in _due(session, now, user_id, None) if not in_browser(o)]
    for offer_id in due:
        with Session(engine) as session:
            offer = session.get_one(Offer, offer_id)
            try:
                if _read(session, offer, http, now):
                    set_closed(session, offer, now)
            except PageError as error:  # recorded on the offer: committed below
                if not in_browser(offer):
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
    _checked(offer, details.closed, now)
    return details.closed


def _checked(offer: Offer, closed: bool, now: datetime) -> None:
    if closed or not api_failed(offer.detail_error):
        offer.detail_error = None
    offer.closed_checked_at = now


def in_browser(offer: Offer) -> bool:
    """Whether the extension reads the offer's page, in Chrome: check_closed leaves it alone.
    Not a LesJeudis offer's: only its API says it is closed."""
    if on_linkedin(offer.url) or read_by_extension(offer.url):
        return True
    return read_in_tab(offer) and lesjeudis_api_url(offer.url) is None


def due_in_browser(
    session: Session, now: datetime, offer_id: int | None = None, user_id: int = LOCAL_USER_ID
) -> list[Offer]:
    """The waiting offers whose page the extension is to read; offer_id: only that one."""
    return [o for o in _due(session, now, user_id, offer_id) if in_browser(o)]


def read_in_browser(session: Session, offer: Offer, html: str, now: datetime) -> bool:
    """Record a page the extension sent; whether it says the offer is closed. One that is not the
    offer is a page it could not read. Does not commit."""
    try:
        closed = read_html(html).closed
    except PageError as error:
        failed_in_browser(session, offer, str(error), now)
        return False
    _checked(offer, closed, now)
    if closed:
        set_closed(session, offer, now)
    return closed


def failed_in_browser(session: Session, offer: Offer, error: str, now: datetime) -> None:
    """Record a page the extension could not read, asked again in 24 hours; the site having taken
    it down (HTTP 404 or 410) closes the offer. Does not commit."""
    offer.closed_checked_at = now
    if offer_removed(error):
        offer.detail_error = None
        set_closed(session, offer, now)
    else:
        offer.detail_error, offer.detail_failed_at = error, now


def _due(session: Session, now: datetime, user_id: int, offer_id: int | None) -> list[Offer]:
    """The offers to read: waiting, or accepted with an application not ended."""
    unended = select(Application.offer_id).where(Application.state.not_in(ENDED_STATES))
    checked = or_(Offer.closed_checked_at.is_(None), Offer.closed_checked_at <= now - CHECK_EVERY)
    query = select(Offer).where(
        Offer.user_id == user_id,
        Offer.origin != OfferOrigin.OLD_WORKFLOW,
        Offer.closed_at.is_(None),
        checked,
        or_(
            Offer.state.in_(_WAITING),
            and_(Offer.state == OfferState.ACCEPTED, Offer.id.in_(unended)),
        ),
    )
    if offer_id is not None:
        query = query.where(Offer.id == offer_id)
    return list(session.scalars(query.order_by(Offer.id)))
