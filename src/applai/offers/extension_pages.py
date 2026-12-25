"""The offer pages the applAI extension reads: which are listed, how each page received is read.

Those sites refuse applAI's requests, so the scan leaves their offers new (EXTENSION_SITES in
applai.watch.details); so does an offer whose https page answered the scan 403, which the
extension reads in a tab whatever its host (read_in_tab). Every minute the extension asks for
them (applai.api.browser), fetches each page with the browser's session and sends its HTML
back. Each offer is screened first, as the scan screens it; without the profile none is
listed. A page received describes its offer as a page read over HTTP would, then the offer is
triaged in the background, not at the next scan.
A page that fails, reported by the extension or with no text, is asked for again only once the
next scan has started (a failure during a scan waits for the following one); after
MAX_PAGE_FAILURES the offer is described from its alert's fields, then triaged.

The pages also list the triaged offers the candidate asked to read again (applai.offers.reread);
the page received for one is read for its text, and the offer is triaged again in the
background. An ask the extension leaves unanswered for REREAD_WITHIN ends when the pages are
listed. Once a day the pages also list each waiting offer of LinkedIn and of the extension's
sites (offers.closed.due_in_browser). The page received is checked for a closed offer as
check_closed does; a failure is recorded on the offer, which is asked for again 24 hours later.

listed gives the pages to read; received and failed pick which of the three reads a page is
(a new offer, an offer asked again, an offer read once already), record it and give what to run
in the background, if anything. They raise Refused, with the HTTP status the route answers.
"""

from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import NamedTuple

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session
from starlette.datastructures import State

from applai.agents import AgentRunner
from applai.models import LOCAL_USER_ID, Offer, OfferState, Scan
from applai.models.base import utc
from applai.offers import closed, reread
from applai.offers.screening import screen_offer, screen_read_title
from applai.offers.triage import retriage_offer, triage_offer
from applai.orchestrator import TransitionError
from applai.profile import Profile, ProfileError, load_profile
from applai.watch import details
from applai.watch.account.linkedin_stop import current_stop
from applai.watch.details import (
    MAX_PAGE_FAILURES,
    PageError,
    describe_offer,
    on_linkedin,
    read_by_extension,
    to_read,
)
from applai.watch.google import describe_google_offer, on_google
from applai.watch.notion import applied_statuses
from applai.watch.scan import Watch
from applai.watch.unreadable import page_failed, unread_statuses

type Later = Callable[[], None]  # run in the background once the page is recorded


class Refused(Exception):
    """A page that is not recorded, with the HTTP status the route answers."""

    def __init__(self, status: int, reason: str) -> None:
        self.status = status
        super().__init__(reason)


class Page(NamedTuple):
    """A page waiting for the extension; in_tab: read in a tab, whatever its host."""

    offer_id: int
    url: str
    in_tab: bool


def read_in_tab(offer: Offer) -> bool:
    """Whether the extension reads an offer's page in a tab of the candidate's Chrome, whatever
    its host: its https page answered HTTP 403 to applAI, a bot filter that serves Chrome. The
    extension's own sites and LinkedIn keep their readers."""
    url = offer.url
    return (
        offer.detail_error == details.page_answered(403)
        and url.lower().startswith("https://")
        and not (on_linkedin(url) or read_by_extension(url))
    )


def _waiting(offer: Offer, last_scan: datetime | None) -> bool:
    """New, read by the extension, and neither failed nor left waiting for LinkedIn's account
    since the last scan started."""
    failed = max(filter(None, (offer.page_failed_at, offer.linkedin_waited_at)), default=None)
    return (
        offer.user_id == LOCAL_USER_ID
        and offer.state == OfferState.NEW
        and (read_by_extension(offer.url) or read_in_tab(offer))
        and (failed is None or (last_scan is not None and last_scan > failed))
    )


def _last_scan(session: Session) -> datetime | None:
    """When the last scan started, running or not: a page that failed during a scan waits for
    the next one to start, not for this one to end."""
    started = select(func.max(Scan.started_at)).where(Scan.user_id == LOCAL_USER_ID)
    return session.scalar(started)


def listed(state: State) -> list[Page]:
    """The pages waiting for the extension: the offers to describe, screened first, the asks to
    read again, the offers due for a closing check."""
    try:
        profile = load_profile(state.data_dir)
    except ProfileError:  # nothing is read unscreened (applai.pipeline.scan)
        return []
    with Session(state.engine) as session:
        last_scan = _last_scan(session)
        reread.expire(session, utc(state.clock()))
        statuses, unread = applied_statuses(state.data_dir), unread_statuses(state.data_dir)
        new = session.scalars(
            select(Offer).where(Offer.state == OfferState.NEW, to_read(unread)).order_by(Offer.id)
        )
        listed = [o for o in new if _waiting(o, last_scan)]
        waiting = [o for o in listed if not screen_offer(session, o, profile, statuses)]
        session.commit()  # the offers screening set aside, the asks that ended
        asked = reread.asked(session)
        again = {o.id for o in asked}  # a page asked again is read for its text, not for closing
        checked = closed.due_in_browser(session, utc(state.clock()))
        checked = [o for o in checked if o.id not in again]
        pages = [*waiting, *asked, *checked]
        if current_stop(session, LOCAL_USER_ID):  # the extension's fetch would use the account
            pages = [o for o in pages if not on_linkedin(o.url)]
        return [Page(o.id, o.url, read_in_tab(o)) for o in pages]


def received(state: State, offer_id: int, html: str) -> Later | None:
    """Record the page's HTML, read as the offer needs; what to run in the background, if any."""
    if _asked_again(state.engine, offer_id):
        return _receive_again(state, offer_id, html)
    if _past_first_read(state.engine, offer_id):
        _receive_closed(state, offer_id, lambda s, o, now: closed.read_in_browser(s, o, html, now))
        return None
    clock, data_dir = state.clock, state.data_dir

    def read(session: Session, offer: Offer, watch: Watch, profile: Profile) -> bool:
        try:
            if on_google(offer.url):
                now = clock().astimezone(UTC).replace(tzinfo=None)
                return describe_google_offer(
                    session, offer, html, profile, data_dir, watch.http, now
                )
            describe_offer(session, offer, data_dir, watch.http, html)
        except PageError as error:
            return _failed(session, offer, str(error), clock())
        return True

    return _receive(state, offer_id, read)


def failed(state: State, offer_id: int, status: int | None) -> Later | None:
    """Record a page the extension could not read (status: the page's, none: not fetched)."""
    error = details.page_answered(status) if status else "the page was not fetched"
    clock = state.clock
    if _asked_again(state.engine, offer_id):
        with Session(state.engine) as session, session.begin():
            reread.fail(session.get_one(Offer, offer_id), error, utc(clock()))
        return None
    if _past_first_read(state.engine, offer_id):
        _receive_closed(
            state, offer_id, lambda s, o, now: closed.failed_in_browser(s, o, error, now)
        )
        return None

    def read(session: Session, offer: Offer, watch: Watch, _profile: Profile) -> bool:
        if not details.offer_removed(error):
            with suppress(PageError):  # no page: only the offer's ATS API can give its text
                describe_offer(session, offer, state.data_dir, watch.http, html="")
                return True
        return _failed(session, offer, error, clock())

    return _receive(state, offer_id, read)


def _receive(
    state: State, offer_id: int, read: Callable[[Session, Offer, Watch, Profile], bool]
) -> Later | None:
    """Run read on a waiting offer and commit; once it is described, triage it in the background."""
    watch: Watch | None = state.watch
    if watch is None:
        raise Refused(503, "The watch is off: applAI was started without it.")
    engine, data_dir = state.engine, state.data_dir
    with Session(engine) as session:
        offer = session.get(Offer, offer_id)
        if offer is None or offer.user_id != LOCAL_USER_ID:
            raise Refused(404, "no such offer")
        if not _waiting(offer, _last_scan(session)):
            raise Refused(409, f"Offer {offer_id} is not waiting for its page.")
        try:
            profile = load_profile(data_dir)
        except ProfileError as error:
            raise Refused(409, f"Offer {offer_id} was not screened: {error}") from None
        if screen_offer(session, offer, profile, applied_statuses(data_dir)):
            session.commit()
            raise Refused(409, f"Offer {offer_id} was set aside by screening.")
        try:
            described = read(session, offer, watch, profile)
        except TransitionError as error:  # a scan set it aside meanwhile
            raise Refused(409, str(error)) from None
        session.commit()
    return partial(triage, engine, data_dir, watch.runner, offer_id) if described else None


def _asked_again(engine: Engine, offer_id: int) -> bool:
    """Whether the candidate asked to read this offer again and no answer ended the ask."""
    with Session(engine) as session:
        offer = session.get(Offer, offer_id)
        return (
            offer is not None and offer.user_id == LOCAL_USER_ID and bool(offer.reread_requested_at)
        )


def _past_first_read(engine: Engine, offer_id: int) -> bool:
    """Whether the offer was read once already: its page is now read to see if it closed."""
    with Session(engine) as session:
        offer = session.get(Offer, offer_id)
        return (
            offer is not None and offer.user_id == LOCAL_USER_ID and offer.state != OfferState.NEW
        )


def _receive_closed(
    state: State, offer_id: int, record: Callable[[Session, Offer, datetime], object]
) -> None:
    """Record a page read for closing, on an offer due for it, else 409: a retry changes nothing."""
    now = utc(state.clock())
    with Session(state.engine) as session:
        if not closed.due_in_browser(session, now, offer_id):
            raise Refused(409, f"Offer {offer_id} is not waiting for its page.")
        try:
            record(session, session.get_one(Offer, offer_id), now)
        except TransitionError as error:  # the candidate decided meanwhile
            raise Refused(409, str(error)) from None
        session.commit()


def _receive_again(state: State, offer_id: int, html: str) -> Later | None:
    """Read the page of an offer asked again; with a text, triage it again in the background."""
    watch: Watch | None = state.watch
    if watch is None:
        raise Refused(503, "The watch is off: applAI was started without it.")
    try:
        profile = load_profile(state.data_dir)
    except ProfileError as error:
        raise Refused(409, f"Offer {offer_id} cannot be read again: {error}") from None
    with Session(state.engine) as session:
        offer = session.get_one(Offer, offer_id)
        now = utc(state.clock())
        text = reread.read_page(session, offer, html, profile, watch.http, now)
        session.commit()
    if text is None:
        return None
    return partial(_triage_again, state, watch.runner, offer_id, text)


def _triage_again(state: State, runner: AgentRunner, offer_id: int, text: str) -> None:
    """Triage the offer on its new text; a failure is recorded on the offer, as its reason."""
    try:
        retriage_offer(runner, state.engine, offer_id, text, load_profile(state.data_dir))
    except Exception as error:
        reread.failed_triage(state.engine, offer_id, error, utc(state.clock()))


def _failed(session: Session, offer: Offer, error: str, now: datetime) -> bool:
    """Record a failed page, asked for again after the next scan; after the last one allowed,
    describe the offer from its alert's fields, except the old workflow's, which has none and is
    set aside (applai.watch.unreadable). Whether it was described."""
    offer.detail_error = error
    offer.page_failed_at = utc(now)
    offer.detail_failed_at = offer.page_failed_at
    if page_failed(session, offer) or offer.page_failures < MAX_PAGE_FAILURES:
        return False
    details.describe_from_alert(session, offer)
    return True


def triage(engine: Engine, data_dir: Path, runner: AgentRunner, offer_id: int) -> None:
    """Triage the offer; a failure, recorded in its trace, leaves it described for the scan.
    An offer a scan is triaging already is left to it (AlreadyRunning)."""
    with suppress(Exception):
        profile = load_profile(data_dir)
        if screen_read_title(engine, offer_id, profile) is None:
            triage_offer(runner, engine, offer_id, profile)
