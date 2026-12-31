"""What the extension reads while a scan runs: Welcome to the Jungle's matches, the Google
site: searches of offers posted only on an ATS (ADR 0018), eFinancialCareers' searches and
Glassdoor's ratings. The routes (applai.api.browser) keep only HTTP; the rules sit here.

Welcome to the Jungle's matches (applai.watch.wttj): GET /wttj-matches gives their first page
until the extension answers, with a page's HTML or a failure; each page posted gives its new
offers and the next page's URL, and a failure or a page with no card is recorded on the last
scan. The extension reads them again at the next scan.

Offers posted only on an ATS (applai.watch.ats_search): GET /ats-search gives the next Google
site: search to read, POST /ats-search takes its results page's HTML (none: the tab did not
load), adds each ATS offer not known yet, and answers the next; a blocked page is recorded on the
last scan, which reads no more of them. eFinancialCareers' searches
(applai.watch.page.efinancialcareers) are given and read in the same round, first when none was
read yet; a blocked page of theirs stops them alone, as one of Google's stops Google's alone.

Glassdoor ratings (applai.watch.glassdoor): while a scan runs, GET /glassdoor gives the next company
to read, POST /glassdoor takes its search page's HTML (none: the tab did not load) and answers
the next; a page that is not the results is recorded on the last scan, and the scan reads no
more. For a company with no file in logos/, the answer also names the logo of the card that gave
the rating, on Glassdoor's media host, which answers only Chrome: the extension posts its bytes
to /glassdoor/logo, which keeps them unless the company has a logo by then.

The new offers are screened, read and triaged in the background as the scan does (take_matches).
An error of a read goes on the last scan, running or not, where the owner sees it (add_errors),
under SCAN_ERRORS_LOCK: the scan writes its own errors there too.
"""

from functools import partial
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import State

from applai.database import hold_write_lock
from applai.models import LOCAL_USER_ID, Offer, OfferState, Scan
from applai.models.base import utc
from applai.offers import extension_pages
from applai.offers.screening import screen_offer
from applai.pipeline.scan import read_new_offer
from applai.profile import Profile, ProfileError, load_profile
from applai.watch import ats_search, glassdoor, wttj
from applai.watch.page import efinancialcareers
from applai.watch.page.logos import LOGOS_DIR, cached_logo, keep_logo
from applai.watch.scan import SCAN_ERRORS_LOCK, Watch


def last_scan(session: Session) -> Scan | None:
    """The last scan, running or not."""
    return session.scalar(
        select(Scan)
        .where(Scan.user_id == LOCAL_USER_ID)
        .order_by(Scan.started_at.desc(), Scan.id.desc())
        .limit(1)
    )


def add_errors(session: Session, errors: list[str]) -> int | None:
    """Add errors to the last scan, where the owner sees them; its id."""
    scan = last_scan(session)
    if scan is not None and errors:
        # Once each: the scan may have written it too. Its end keeps them (applai.pipeline.scan).
        scan.errors = list(dict.fromkeys([*scan.errors, *errors]))
    return scan and scan.id


def take_matches(state: State, watch: Watch, offer_ids: list[int]) -> None:
    """Screen, read and triage the new offers as the scan does."""
    try:
        profile = load_profile(state.data_dir)
    except ProfileError:  # nothing is read unscreened: the scan says why
        return
    errors: list[str] = []
    for offer_id in offer_ids:
        if read_new_offer(state.engine, state.data_dir, watch, profile, offer_id, errors):
            extension_pages.triage(state.engine, state.data_dir, watch.runner, offer_id)
    if errors:
        with SCAN_ERRORS_LOCK, Session(state.engine) as session, session.begin():
            add_errors(session, errors)


def matches_due(state: State) -> bool:
    """Whether the first page of the matches is to be read: once per scan, running or ended."""
    with Session(state.engine) as session:
        scan = last_scan(session)
    return state.watch is not None and scan is not None and scan.id != state.wttj_answered


def matches_answered(state: State, errors: list[str]) -> None:
    """The extension answered for the matches (offers or a failure): it reads them again only at
    the next scan."""
    with SCAN_ERRORS_LOCK, Session(state.engine) as session, session.begin():
        state.wttj_answered = add_errors(session, errors)


def end_signed_out(state: State) -> None:
    """The candidate is signed in to Welcome to the Jungle: the last scan no longer says not, and
    the matches it left unread are due again."""
    with SCAN_ERRORS_LOCK, Session(state.engine) as session, session.begin():
        if (scan := last_scan(session)) and wttj.SIGNED_OUT in scan.errors:
            scan.errors = [error for error in scan.errors if error != wttj.SIGNED_OUT]
            state.wttj_answered = None


def receive_matches(
    state: State, html: str, page_number: int, url: str
) -> tuple[list[int], str | None]:
    """Make each card of a page not known yet a new offer; a page with no card records why on the
    last scan, and ends the round. The new offers' ids, and the next page's URL."""
    page = wttj.read_matches(html)
    with Session(state.engine) as session, session.begin():
        hold_write_lock(session)
        added = wttj.add_matches(session, page.matches, utc(state.clock()))
    missing = wttj.SIGNED_OUT if page.signed_out else wttj.NO_CARD
    why = [] if page.matches or page.empty else [missing]
    matches_answered(state, why)
    more = page_number < wttj.MAX_PAGES and not why
    return added, wttj.next_page(url, page.has_next) if more else None


def next_search(state: State) -> tuple[str | None, str | None]:
    """The next search to read, while a scan runs, and its URL: none once the scan was blocked on
    both sites, or read as many as it may (applai.watch.ats_search)."""
    scanner = state.scanner  # applai.pipeline.scanner.Scanner, or none
    try:
        profile = load_profile(state.data_dir)
    except ProfileError:  # nothing is read unscreened (applai.pipeline.scan)
        return None, None
    with Session(state.engine) as session:
        scan = last_scan(session)
        running = state.watch is not None and scanner is not None and scanner.status().running
        query = None
        if running and scan is not None:
            sites = (efinancialcareers, ats_search)
            left = [q for s in sites if s.BLOCKED not in scan.errors for q in s.queries(profile)]
            now = utc(state.clock())
            query = ats_search.next_query(session, left, now, scan.started_at, LOCAL_USER_ID)
    if query is None or efinancialcareers.is_search(query):
        return query, query
    return query, ats_search.search_url(query)


def receive_search(state: State, query: str, html: str | None) -> list[int]:
    """Make each offer of a results page not known yet a new offer, and keep the search read; a
    page that is not the results is recorded on the last scan, whose other searches of that site
    then wait. The new offers' ids."""
    site = efinancialcareers if efinancialcareers.is_search(query) else ats_search
    found = site.read_results(html) if html is not None else None
    added: list[int] = []
    now = utc(state.clock())
    # Serialised: two posts of one page read the known offers in turn, and add each once.
    with SCAN_ERRORS_LOCK, Session(state.engine) as session, session.begin():
        hold_write_lock(session)
        if found is None:
            add_errors(session, [site.BLOCKED])
        else:
            added = wttj.add_matches(session, found, now, source=site.SOURCE)
            ats_search.record(session, LOCAL_USER_ID, query, now)
    return added


def _asks_nothing(session: Session, offer: Offer, profile: Profile, logos: Path) -> bool:
    """Whether Glassdoor is not asked for an offer: a new one screening sets aside, or one added
    by hand, asked for its logo alone, that has one."""
    if offer.state == OfferState.ACCEPTED:
        return bool(offer.logo or cached_logo(offer.company, logos))
    return screen_offer(session, offer, profile) is not None


def next_company(state: State) -> tuple[str | None, str | None]:
    """The next company whose rating to read, while a scan runs, and its Glassdoor URL: none once
    the scan found a page it could not read, or read as many as it may (applai.watch.glassdoor)."""
    scanner = state.scanner  # applai.pipeline.scanner.Scanner, or none
    try:
        profile = load_profile(state.data_dir)
    except ProfileError:  # nothing is read unscreened (applai.pipeline.scan)
        return None, None
    with Session(state.engine) as session:
        scan = last_scan(session)
        running = state.watch is not None and scanner is not None and scanner.status().running
        company = None
        if running and scan is not None and glassdoor.UNREADABLE not in scan.errors:
            skip = partial(_asks_nothing, profile=profile, logos=state.data_dir / LOGOS_DIR)
            now = utc(state.clock())
            company = glassdoor.next_company(session, skip, now, scan.started_at, LOCAL_USER_ID)
        session.commit()  # the offers screening set aside
    return company, company and glassdoor.search_url(company)


def receive_rating(state: State, company: str, html: str | None) -> str | None:
    """Keep the rating of a company's search page; a page that is not the results is recorded on
    the last scan, whose other companies then wait. The URL of the card's logo, when the company
    has none in logos/ yet."""
    page = glassdoor.read_search(html) if html is not None else None
    readable = page is not None and page.readable
    with SCAN_ERRORS_LOCK, Session(state.engine) as session, session.begin():
        now = utc(state.clock())
        read = page if readable else None
        card_logo = glassdoor.record(session, LOCAL_USER_ID, company, read, now)
        if not readable:
            add_errors(session, [glassdoor.UNREADABLE])
    return None if cached_logo(company, state.data_dir / LOGOS_DIR) else card_logo


def receive_logo(state: State, company: str, content_type: str, content: bytes) -> bool:
    """Keep the logo the extension fetched from Glassdoor for a company that has none; one already
    kept stays. Whether the image is one (logos.keep_logo)."""
    logos = state.data_dir / LOGOS_DIR
    return bool(keep_logo(company, content_type.lower(), content, logos))
