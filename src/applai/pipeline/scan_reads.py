"""What the extension reads while a scan runs: Welcome to the Jungle's matches and the Google
site: searches of offers posted only on an ATS (ADR 0018). The routes (applai.api.browser) keep
only HTTP; the rules sit here.

Welcome to the Jungle's matches (applai.watch.wttj): GET /wttj-matches gives their first page
until the extension answers, with a page's HTML or a failure; each page posted gives its new
offers and the next page's URL, and a failure or a page with no card is recorded on the last
scan. The extension reads them again at the next scan.

Offers posted only on an ATS (applai.watch.ats_search): GET /ats-search gives the next Google
site: search to read, POST /ats-search takes its results page's HTML (none: the tab did not
load), adds each ATS offer not known yet, and answers the next; a blocked page is recorded on the
last scan, which reads no more searches.

The new offers are screened, read and triaged in the background as the scan does (take_matches).
An error of a read goes on the last scan, running or not, where the owner sees it (add_errors),
under SCAN_ERRORS_LOCK: the scan writes its own errors there too.
"""

from contextlib import suppress
from pathlib import Path

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from starlette.datastructures import State

from applai.agents import AgentRunner
from applai.models import LOCAL_USER_ID, Scan
from applai.models.base import utc
from applai.offers.screening import screen_read_title
from applai.offers.triage import triage_offer
from applai.pipeline.scan import read_new_offer
from applai.profile import ProfileError, load_profile
from applai.watch import ats_search, wttj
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


def triage(engine: Engine, data_dir: Path, runner: AgentRunner, offer_id: int) -> None:
    """Triage the offer; a failure, recorded in its trace, leaves it described for the scan.
    An offer a scan is triaging already is left to it (AlreadyRunning)."""
    with suppress(Exception):
        profile = load_profile(data_dir)
        if screen_read_title(engine, offer_id, profile) is None:
            triage_offer(runner, engine, offer_id, profile)


def take_matches(state: State, watch: Watch, offer_ids: list[int]) -> None:
    """Screen, read and triage the new offers as the scan does."""
    try:
        profile = load_profile(state.data_dir)
    except ProfileError:  # nothing is read unscreened: the scan says why
        return
    errors: list[str] = []
    for offer_id in offer_ids:
        if read_new_offer(state.engine, state.data_dir, watch, profile, offer_id, errors):
            triage(state.engine, state.data_dir, watch.runner, offer_id)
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


def receive_matches(
    state: State, html: str, page_number: int, url: str
) -> tuple[list[int], str | None]:
    """Make each card of a page not known yet a new offer; a page with no card records why on the
    last scan, and ends the round. The new offers' ids, and the next page's URL."""
    page = wttj.read_matches(html)
    with Session(state.engine) as session, session.begin():
        added = wttj.add_matches(session, page.matches, utc(state.clock()))
    missing = wttj.SIGNED_OUT if page.signed_out else wttj.NO_CARD
    why = [] if page.matches or page.empty else [missing]
    matches_answered(state, why)
    more = page_number < wttj.MAX_PAGES and not why
    return added, wttj.next_page(url, page.has_next) if more else None


def next_search(state: State) -> tuple[str | None, str | None]:
    """The next search to read, while a scan runs, and its Google URL: none once the scan was
    blocked, or read as many as it may (applai.watch.ats_search)."""
    scanner = state.scanner  # applai.pipeline.scanner.Scanner, or none
    try:
        profile = load_profile(state.data_dir)
    except ProfileError:  # nothing is read unscreened (applai.pipeline.scan)
        return None, None
    with Session(state.engine) as session:
        scan = last_scan(session)
        running = state.watch is not None and scanner is not None and scanner.status().running
        query = None
        if running and scan is not None and ats_search.BLOCKED not in scan.errors:
            now = utc(state.clock())
            query = ats_search.next_query(session, profile, now, scan.started_at, LOCAL_USER_ID)
    return query, query and ats_search.search_url(query)


def receive_search(state: State, query: str, html: str | None) -> list[int]:
    """Make each ATS offer of a results page not known yet a new offer, and keep the search read;
    a page that is not the results is recorded on the last scan, whose other searches then wait.
    The new offers' ids."""
    found = ats_search.read_results(html) if html is not None else None
    added: list[int] = []
    now = utc(state.clock())
    # Serialised: two posts of one page read the known offers in turn, and add each once.
    with SCAN_ERRORS_LOCK, Session(state.engine) as session, session.begin():
        if found is None:
            add_errors(session, [ats_search.BLOCKED])
        else:
            added = wttj.add_matches(session, found, now, source=ats_search.SOURCE)
            ats_search.record(session, LOCAL_USER_ID, query, now)
    return added
