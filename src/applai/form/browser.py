"""JobTeaser's, Welcome to the Jungle's, Google's, Workday's and Workable's pages, and the
applications' forms filled and sent, through the applAI extension in the candidate's own Chrome
(ADR 0005).

Those sites refuse applAI's requests, so the scan leaves their offers new (EXTENSION_SITES in
applai.watch.details). Every minute the extension (extension/) asks for them, fetches each page with
the browser's session and sends its HTML back. Only the extension's origin reaches the pages
routes (applai.app.SameOriginWrites). Each offer is screened first, as the scan screens it;
without the profile none is listed. A page received describes its offer as a page read over
HTTP would, then the offer is triaged in the background, not at the next scan. A page that
fails, reported by the extension or with no text, is asked for again only once the next scan
has started (a failure during a scan waits for the following one); after MAX_PAGE_FAILURES
the offer is described from its alert's fields, then triaged.

LinkedIn, JobTeaser and Welcome to the Jungle's job pages: an accepted offer's application has no
form URL, its error says it waits
for its page (texts.capture). It is listed for the extension (GET /apply-links), which fetches
the offer page with the browser's session, clicking nothing, and sends back its HTML, or a
failure. Code takes the form's URL from the page's Postuler link, or records an error asking
the candidate to paste one. One answer ends the wait, never asked again; a URL pasted meanwhile
is kept (409). A board's offer waiting for its Google Jobs search (google_waiting) is listed
with that search's URL, read in a tab: its card's employer or ATS link is the form; with none,
or a failure, the form is found as without the search (applai.texts.capture).

Once that answer ends the form's URL step, with a URL or none, the form_reader agent reads the
form (applai.texts.form_reader, ADR 0013). The extension reads no form and clicks no « Postuler »:
a tab it kept at a sign-in page that no longer shows one is reported (signed_in), and the
failure it paused is cleared.
The pages also list the triaged offers the candidate asked to read again (applai.offers.reread); the
page received for one is read for its text, and the offer is triaged again in the background.
An ask the extension leaves unanswered for REREAD_WITHIN ends when the pages are listed.
Once a day the pages also list each waiting offer of LinkedIn and of the extension's sites
(offers.closed.due_in_browser). The page received is checked for a closed offer as check_closed
does; a failure is recorded on the offer, which is asked for again 24 hours later. The apply
page of an accepted offer (GET /apply-links) is checked too, and a closed offer is not listed
again, nor its link used.

Filling: the form_filler agent fills every form, whoever read it (applai.form.form_filler, ADR
0013); the extension fills none. Its ask for the locks (GET /locks), each minute and before
each send, starts the agent once answered. form_filled moves a form the agent filled.
Fill again, « Reprendre la candidature »: the candidate's ask (POST /api/applications/{id}/
fill-again) clears its send authorization and ends fast apply (fill_again, applai.apply.fast_apply):
the candidate authorizes that send. The agent fills it again in a new tab; the form filled
again is reviewed again, its old problems dropped, and a form checked or validated moves back
to reviewed: the candidate checks it again first.

Send lock (ADR 0011): a filling agent's hook (applai.chrome.hook) posts the tab its agent opened
for an application; the extension lists the tabs (GET /locks), locks each against sending and
reports it set, or failed: the lock then ends, the application shows fill_lock_failed in its
state, and the hook stops the agent. Each lock listed gives its application's allowed hosts,
where lock.js lets a « Postuler » link open the form. While form_reader or form_filler works in
a copilot application's tab, GET /locks says it is working (the extension frames the tab) and
gives its hosts (applai.chrome.settings.allowed_hosts); the extension
reports the tab leaving them as a failure with reason left_site, which ends the lock as one
failed, shows fill_tab_left, and keeps the tab for « Réessayer ». The next agent's tab replaces
the lock and clears the failure. Final validation lifts the lock: the tab is no longer listed,
and sends as any other; a validated form the agent is asked to fill again is locked again, in
its new tab.

Welcome to the Jungle's matches (watch.wttj): while a scan runs, GET /wttj-matches gives their
first page until the extension answers, with a page's HTML or a failure; each page posted gives
its new offers and the next page's URL, and a failure or a page with no card is recorded on the
last scan. The extension reads them again at the next scan.

Glassdoor ratings (applai.watch.glassdoor): while a scan runs, GET /glassdoor gives the next company
to read, POST /glassdoor takes its search page's HTML (none: the tab did not load) and answers
the next; a page that is not the results is recorded on the last scan, and the scan reads no
more. For a company with no file in logos/, the answer also names the logo of the card that gave
the rating, on Glassdoor's media host, which answers only Chrome: the extension posts its bytes
to /glassdoor/logo, which keeps them unless the company has a logo by then.

Offers posted only on an ATS (applai.watch.ats_search): while a scan runs, GET /ats-search gives
the next Google site: search to read, POST /ats-search takes its results page's HTML (none: the
tab did not load), adds each ATS offer not known yet, and answers the next; a blocked page is
recorded on the last scan, which reads no more searches.

Tabs: each minute the extension posts the URLs of the tabs of its "ApplAI" group, no other tab;
Applications shows whether each filled form's tab is open (applai.applications). Without a
post within CONNECTED_FOR the answer is unknown, not closed. An agent's tab is in no such group:
it shows open while its lock stands, closed once the extension reports the lock failed.
"""

import base64
import binascii
import json
import re
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session
from starlette.datastructures import State

from applai.agents import AgentRunner, AlreadyRunning
from applai.apply import fast_apply
from applai.chrome.settings import allowed_hosts
from applai.form import filling, validation
from applai.models import LOCAL_USER_ID, Application, Offer, OfferOrigin, OfferState, Scan
from applai.offers import closed, reread
from applai.offers.screening import screen_offer, screen_read_title
from applai.offers.triage import retriage_offer, triage_offer
from applai.orchestrator import ENDED_STATES, Actor, ApplicationState, TransitionError, move
from applai.profile import Profile, ProfileError, load_profile
from applai.settings import SettingsError, filling_agents_max, final_validation_max
from applai.texts import form_reader
from applai.texts.capture import (
    GOOGLE_WAITING,
    MAX_FIELDS,
    MAX_LABEL,
    WAITING,
    FormNotFound,
    found_by_search,
    jobteaser_apply_url,
    landed,
    linkedin_apply_url,
    on_wttj_job,
    wttj_apply_url,
)
from applai.watch import ats_search, details, glassdoor, wttj
from applai.watch.details import (
    LOGOS_DIR,
    MAX_LOGO_BYTES,
    MAX_PAGE_FAILURES,
    PageError,
    cached_logo,
    describe_offer,
    keep_logo,
    on_jobteaser,
    on_linkedin,
    read_by_extension,
    to_read,
)
from applai.watch.google import describe_google_offer, jobs_search_url, on_google
from applai.watch.notion import applied_statuses
from applai.watch.scan import SCAN_ERRORS_LOCK, Clock, Watch

CONNECTED_FOR = timedelta(minutes=5)  # after the extension's last ask
MAX_TEXT = 20_000  # characters of a field's value
MAX_URL = 4096  # characters of a tab's URL
MAX_TABS = 500  # tabs posted at once
EXTENSION_HEADER = "X-ApplAI-Extension"
SHIPPED_HEADER = "X-ApplAI-Shipped-Extension"  # the version in extension/manifest.json
EXTENSION_MANIFEST = Path(__file__).resolve().parents[3] / "extension" / "manifest.json"
_VERSION = re.compile(r"\d+(?:\.\d+)*")


def parse_version(raw: str | None) -> tuple[int, ...] | None:
    """Parse a dotted numeric version like '0.3.1' as an int tuple, or None when invalid."""
    text = (raw or "").strip()
    if not _VERSION.fullmatch(text):
        return None
    return tuple(int(part) for part in text.split("."))


def shipped_extension_version(manifest: Path | None = None) -> tuple[int, ...]:
    """The version in extension/manifest.json, parsed for numeric comparison."""
    path = manifest or EXTENSION_MANIFEST
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    raw: Any = cast(dict[str, Any], data).get("version") if isinstance(data, dict) else None
    parsed = parse_version(raw if isinstance(raw, str) else None)
    if parsed is None:
        raise ValueError(f"Invalid extension version in {path}")
    return parsed


def extension_outdated(version: str | None, manifest: Path | None = None) -> bool:
    """Whether the extension's last version is missing, invalid, or older than shipped."""
    parsed = parse_version(version)
    if parsed is None:
        return True
    shipped = shipped_extension_version(manifest)
    width = max(len(parsed), len(shipped))
    return (*parsed, *(0,) * (width - len(parsed))) < (*shipped, *(0,) * (width - len(shipped)))


def _record_extension_version(request: Request, response: Response) -> None:
    """Remember X-ApplAI-Extension on extension routes, never on /api/browser/status, and answer
    with the shipped version: an older extension reloads itself from its folder."""
    if request.url.path != f"{router.prefix}/status":
        request.app.state.extension_version = request.headers.get(EXTENSION_HEADER)
    with suppress(
        OSError, ValueError
    ):  # a broken manifest is the services' to say, not a failed ask
        response.headers[SHIPPED_HEADER] = ".".join(map(str, shipped_extension_version()))


router = APIRouter(prefix="/api/browser", dependencies=[Depends(_record_extension_version)])


class PageToRead(BaseModel):
    offer_id: int
    url: str


class PageSent(BaseModel):
    html: str


class PageFailed(BaseModel):
    status: int | None = Field(None, ge=100, le=599)  # the page's; none: it was not fetched


class BrowserStatus(BaseModel):
    connected: bool  # the extension asked within CONNECTED_FOR
    last_asked_at: datetime | None


def _waiting(offer: Offer, last_scan: datetime | None) -> bool:
    """New, read by the extension, and not failed since the last scan started."""
    failed = offer.page_failed_at
    return (
        offer.user_id == LOCAL_USER_ID
        and offer.state == OfferState.NEW
        and read_by_extension(offer.url)
        and (failed is None or (last_scan is not None and last_scan > failed))
    )


def _last_scan(session: Session) -> datetime | None:
    """When the last scan started, running or not: a page that failed during a scan waits for
    the next one to start, not for this one to end."""
    started = select(func.max(Scan.started_at)).where(Scan.user_id == LOCAL_USER_ID)
    return session.scalar(started)


@router.get("/pages")
def pages(request: Request) -> list[PageToRead]:
    """The pages waiting for the extension; the time of this ask is kept for the status."""
    request.app.state.extension_asked_at = request.app.state.clock()
    try:
        profile = load_profile(request.app.state.data_dir)
    except ProfileError:  # nothing is read unscreened (applai.pipeline.scan)
        return []
    with Session(request.app.state.engine) as session:
        last_scan = _last_scan(session)
        reread.expire(session, utc(request.app.state.clock()))
        statuses = applied_statuses(request.app.state.data_dir)
        new = session.scalars(
            select(Offer).where(Offer.state == OfferState.NEW, to_read(statuses)).order_by(Offer.id)
        )
        listed = [o for o in new if _waiting(o, last_scan)]
        waiting = [o for o in listed if not screen_offer(session, o, profile, statuses)]
        session.commit()  # the offers screening set aside, the asks that ended
        asked = reread.asked(session)
        again = {o.id for o in asked}  # a page asked again is read for its text, not for closing
        checked = closed.due_in_browser(session, utc(request.app.state.clock()))
        checked = [o for o in checked if o.id not in again]
        return [PageToRead(offer_id=o.id, url=o.url) for o in [*waiting, *asked, *checked]]


@router.post("/pages/{offer_id}", status_code=204)
def page_sent(offer_id: int, body: PageSent, request: Request, later: BackgroundTasks) -> None:
    """Describe a waiting offer from its page's HTML; a page with no text is a failure."""
    clock, data_dir = request.app.state.clock, request.app.state.data_dir
    if _asked_again(request, offer_id):
        return _receive_again(request, offer_id, later, body.html)
    if _past_first_read(request, offer_id):
        return _receive_closed(
            request, offer_id, lambda s, o, now: closed.read_in_browser(s, o, body.html, now)
        )

    def read(session: Session, offer: Offer, watch: Watch, profile: Profile) -> bool:
        try:
            if on_google(offer.url):
                now = clock().astimezone(UTC).replace(tzinfo=None)
                return describe_google_offer(
                    session, offer, body.html, profile, data_dir, watch.http, now
                )
            describe_offer(session, offer, data_dir, watch.http, body.html)
        except PageError as error:
            return _failed(session, offer, str(error), clock())
        return True

    _receive(request, offer_id, later, read)


@router.post("/pages/{offer_id}/failure", status_code=204)
def page_failed(offer_id: int, body: PageFailed, request: Request, later: BackgroundTasks) -> None:
    """Record a page the extension could not read."""
    error = details.page_answered(body.status) if body.status else "the page was not fetched"
    clock = request.app.state.clock
    if _asked_again(request, offer_id):
        with Session(request.app.state.engine) as session, session.begin():
            reread.fail(session.get_one(Offer, offer_id), error, utc(clock()))
        return
    if _past_first_read(request, offer_id):
        return _receive_closed(
            request, offer_id, lambda s, o, now: closed.failed_in_browser(s, o, error, now)
        )
    _receive(request, offer_id, later, lambda s, o, _w, _p: _failed(s, o, error, clock()))


def _receive(
    request: Request,
    offer_id: int,
    later: BackgroundTasks,
    read: Callable[[Session, Offer, Watch, Profile], bool],
) -> None:
    """Run read on a waiting offer and commit; once it is described, triage it in the background."""
    watch: Watch | None = request.app.state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    engine, data_dir = request.app.state.engine, request.app.state.data_dir
    with Session(engine) as session:
        offer = session.get(Offer, offer_id)
        if offer is None or offer.user_id != LOCAL_USER_ID:
            raise HTTPException(404, "no such offer")
        if not _waiting(offer, _last_scan(session)):
            raise HTTPException(409, f"Offer {offer_id} is not waiting for its page.")
        try:
            profile = load_profile(data_dir)
        except ProfileError as error:
            raise HTTPException(409, f"Offer {offer_id} was not screened: {error}") from None
        if screen_offer(session, offer, profile, applied_statuses(data_dir)):
            session.commit()
            raise HTTPException(409, f"Offer {offer_id} was set aside by screening.")
        try:
            described = read(session, offer, watch, profile)
        except TransitionError as error:  # a scan set it aside meanwhile
            raise HTTPException(409, str(error)) from None
        session.commit()
    if described:
        later.add_task(_triage, engine, data_dir, watch.runner, offer_id)


def utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)  # as the scans' times


def _asked_again(request: Request, offer_id: int) -> bool:
    """Whether the candidate asked to read this offer again and no answer ended the ask."""
    with Session(request.app.state.engine) as session:
        offer = session.get(Offer, offer_id)
        return (
            offer is not None and offer.user_id == LOCAL_USER_ID and bool(offer.reread_requested_at)
        )


def _past_first_read(request: Request, offer_id: int) -> bool:
    """Whether the offer was read once already: its page is now read to see if it closed."""
    with Session(request.app.state.engine) as session:
        offer = session.get(Offer, offer_id)
        return (
            offer is not None and offer.user_id == LOCAL_USER_ID and offer.state != OfferState.NEW
        )


def _receive_closed(
    request: Request, offer_id: int, record: Callable[[Session, Offer, datetime], object]
) -> None:
    """Record a page read for closing, on an offer due for it, else 409: a retry changes nothing."""
    now = utc(request.app.state.clock())
    with Session(request.app.state.engine) as session:
        if not closed.due_in_browser(session, now, offer_id):
            raise HTTPException(409, f"Offer {offer_id} is not waiting for its page.")
        try:
            record(session, session.get_one(Offer, offer_id), now)
        except TransitionError as error:  # the candidate decided meanwhile
            raise HTTPException(409, str(error)) from None
        session.commit()


def _receive_again(request: Request, offer_id: int, later: BackgroundTasks, html: str) -> None:
    """Read the page of an offer asked again; with a text, triage it again in the background."""
    watch: Watch | None = request.app.state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    state = request.app.state
    try:
        profile = load_profile(state.data_dir)
    except ProfileError as error:
        raise HTTPException(409, f"Offer {offer_id} cannot be read again: {error}") from None
    with Session(state.engine) as session:
        offer = session.get_one(Offer, offer_id)
        now = utc(state.clock())
        text = reread.read_page(session, offer, html, profile, watch.http, now)
        session.commit()
    if text is not None:
        args = (state.engine, state.data_dir, watch.runner, offer_id, text, state.clock)
        later.add_task(_triage_again, *args)


def _triage_again(
    engine: Engine, data_dir: Path, runner: AgentRunner, offer_id: int, text: str, clock: Clock
) -> None:
    """Triage the offer on its new text; a failure is recorded on the offer, as its reason."""
    try:
        retriage_offer(runner, engine, offer_id, text, load_profile(data_dir))
    except Exception as error:
        reread.failed_triage(engine, offer_id, error, utc(clock()))


def _failed(session: Session, offer: Offer, error: str, now: datetime) -> bool:
    """Record a failed page, asked for again after the next scan; after the last one allowed,
    describe the offer from its alert's fields, except the old workflow's, which has none and is
    asked for again. Whether it was described."""
    offer.detail_error = error
    offer.page_failures += 1
    offer.page_failed_at = utc(now)
    offer.detail_failed_at = offer.page_failed_at
    if offer.page_failures < MAX_PAGE_FAILURES or offer.origin == OfferOrigin.OLD_WORKFLOW:
        return False
    details.describe_from_alert(session, offer)
    return True


def _triage(engine: Engine, data_dir: Path, runner: AgentRunner, offer_id: int) -> None:
    """Triage the offer; a failure, recorded in its trace, leaves it described for the scan.
    An offer a scan is triaging already is left to it (AlreadyRunning)."""
    with suppress(Exception):
        profile = load_profile(data_dir)
        if screen_read_title(engine, offer_id, profile) is None:
            triage_offer(runner, engine, offer_id, profile)


class MatchesToRead(BaseModel):
    url: str | None  # the first matches page, while the running scan waits for it


class MatchesSent(BaseModel):
    page: int = Field(ge=1, le=wttj.MAX_PAGES)  # in the extension's round, across the lists
    url: str = Field(pattern=rf"^{wttj.PAGE.pattern}$")  # pydantic's pattern is unanchored
    html: str


class MatchesRead(BaseModel):
    new_offers: int
    next_page: str | None  # none: the extension stops


def _last_scan_errors(session: Session, errors: list[str]) -> int | None:
    """Add errors to the last scan, running or not, where the owner sees them; its id."""
    scan = session.scalar(select(Scan).where(Scan.user_id == LOCAL_USER_ID)
                          .order_by(Scan.started_at.desc(), Scan.id.desc()).limit(1))  # fmt: skip
    if scan is not None and errors:
        # Once each: the scan may have written it too. Its end keeps them (applai.pipeline.scan).
        scan.errors = list(dict.fromkeys([*scan.errors, *errors]))
    return scan and scan.id


def _matches_answered(request: Request, errors: list[str]) -> None:
    """The extension answered for the matches (offers or a failure): it reads them again only at
    the next scan."""
    with SCAN_ERRORS_LOCK, Session(request.app.state.engine) as session, session.begin():
        request.app.state.wttj_answered = _last_scan_errors(session, errors)


@router.get("/wttj-matches")
def wttj_matches(request: Request) -> MatchesToRead:
    """Welcome to the Jungle's matches page (applai.watch.wttj), to read once per scan, running or
    ended: the extension asks once a minute, after a short scan has ended."""
    state = request.app.state
    with Session(state.engine) as session:
        last = _last_scan_errors(session, [])
    due = state.watch is not None and last is not None and last != state.wttj_answered
    return MatchesToRead(url=wttj.page_url(1) if due else None)


@router.post("/wttj-matches")
def wttj_matches_sent(body: MatchesSent, request: Request, later: BackgroundTasks) -> MatchesRead:
    """Make each card not known yet a new offer, screened, read and triaged in the background as
    the scan does; a page with no card records why on the last scan, and ends the round."""
    state = request.app.state
    watch: Watch | None = state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    page = wttj.read_matches(body.html)
    with Session(state.engine) as session, session.begin():
        added = wttj.add_matches(session, page.matches, utc(state.clock()))
    missing = wttj.SIGNED_OUT if page.signed_out else wttj.NO_CARD
    why = [] if page.matches or page.empty else [missing]
    _matches_answered(request, why)
    later.add_task(_take_matches, state.engine, state.data_dir, watch, added, state.read_new_offer)
    more = body.page < wttj.MAX_PAGES and not why
    return MatchesRead(
        new_offers=len(added), next_page=wttj.next_page(body.url, page.has_next) if more else None
    )


@router.post("/wttj-matches/failure", status_code=204)
def wttj_matches_failed(request: Request) -> None:
    """The extension could not read the matches page: recorded on the last scan."""
    _matches_answered(request, [wttj.NOT_READ])


def _take_matches(
    engine: Engine,
    data_dir: Path,
    watch: Watch,
    offer_ids: list[int],
    read_new_offer: Callable[[Engine, Path, Watch, Profile, int, list[str]], bool],
) -> None:
    """Screen, read and triage the matches' new offers, as the scan does (read_new_offer, handed
    in by the caller: ADR 0018); a failure goes to the last scan's errors, and the next scan takes
    the offer again."""
    try:
        profile = load_profile(data_dir)
    except ProfileError:  # nothing is read unscreened: the scan says why
        return
    errors: list[str] = []
    for offer_id in offer_ids:
        if read_new_offer(engine, data_dir, watch, profile, offer_id, errors):
            _triage(engine, data_dir, watch.runner, offer_id)
    if errors:
        with SCAN_ERRORS_LOCK, Session(engine) as session, session.begin():
            _last_scan_errors(session, errors)


class GlassdoorToRead(BaseModel):
    company: str | None  # none: the extension reads nothing more
    url: str | None  # its Glassdoor search


class GlassdoorSent(BaseModel):
    company: str = Field(min_length=1, max_length=200)
    html: str | None = None  # none: the tab did not load


class GlassdoorLogo(BaseModel):
    company: str  # the company just read, which has no logo yet
    url: str  # its card's logo, on glassdoor.MEDIA


class GlassdoorRead(GlassdoorToRead):
    logo: GlassdoorLogo | None  # the image the extension fetches and posts to /glassdoor/logo


class GlassdoorLogoSent(BaseModel):
    company: str = Field(min_length=1, max_length=200)
    type: str = Field(max_length=100)  # the image's Content-Type
    data: str = Field(max_length=4 * -(-MAX_LOGO_BYTES // 3))  # its bytes, in base64


def _glassdoor_next(request: Request) -> GlassdoorToRead:
    """The next company to read, while a scan runs: none once the scan found a page it could
    not read, or read as many as it may (applai.watch.glassdoor)."""
    state = request.app.state
    scanner = state.scanner  # applai.pipeline.scanner.Scanner, or none
    try:
        profile = load_profile(state.data_dir)
    except ProfileError:  # nothing is read unscreened (applai.pipeline.scan)
        return GlassdoorToRead(company=None, url=None)
    with Session(state.engine) as session:
        scan = session.scalar(
            select(Scan)
            .where(Scan.user_id == LOCAL_USER_ID)
            .order_by(Scan.started_at.desc(), Scan.id.desc())
            .limit(1)
        )
        running = state.watch is not None and scanner is not None and scanner.status().running
        company = None
        if running and scan is not None and glassdoor.UNREADABLE not in scan.errors:
            now = utc(state.clock())
            company = glassdoor.next_company(
                session,
                lambda s, o: screen_offer(s, o, profile),
                now,
                scan.started_at,
                LOCAL_USER_ID,
            )
        session.commit()  # the offers screening set aside
    return GlassdoorToRead(company=company, url=company and glassdoor.search_url(company))


@router.get("/glassdoor")
def glassdoor_asked(request: Request) -> GlassdoorToRead:
    """The company whose Glassdoor rating the extension reads next (applai.watch.glassdoor)."""
    return _glassdoor_next(request)


@router.post("/glassdoor")
def glassdoor_sent(body: GlassdoorSent, request: Request) -> GlassdoorRead:
    """Keep the rating of a company's search page, or that the page was unreadable: recorded on
    the last scan, whose other companies then wait. Answers the next company to read, and the
    logo of the card that gave the rating when the company has none in logos/ yet."""
    state = request.app.state
    page = glassdoor.read_search(body.html) if body.html is not None else None
    readable = page is not None and page.readable
    with SCAN_ERRORS_LOCK, Session(state.engine) as session, session.begin():
        card_logo = glassdoor.record(session, LOCAL_USER_ID, body.company,
                                     page if readable else None, utc(state.clock()))  # fmt: skip
        if not readable:
            _last_scan_errors(session, [glassdoor.UNREADABLE])
    kept = cached_logo(body.company, state.data_dir / LOGOS_DIR)
    wanted = card_logo if card_logo and not kept else None
    logo = GlassdoorLogo(company=body.company, url=wanted) if wanted else None
    return GlassdoorRead(**_glassdoor_next(request).model_dump(), logo=logo)


@router.post("/glassdoor/logo", status_code=204)
def glassdoor_logo(body: GlassdoorLogoSent, request: Request) -> None:
    """Keep the logo the extension fetched from Glassdoor for a company that has none; one
    already kept stays. An image that is not one, or too big, keeps nothing: 422."""
    try:
        content = base64.b64decode(body.data, validate=True)
    except binascii.Error:
        raise HTTPException(422, "not base64") from None
    logos = request.app.state.data_dir / LOGOS_DIR
    if not keep_logo(body.company, body.type.lower(), content, logos):
        raise HTTPException(422, "not a logo")


class AtsSearchToRead(BaseModel):
    query: str | None  # none: the extension reads nothing more
    url: str | None  # its Google search


class AtsSearchSent(BaseModel):
    query: str = Field(min_length=1, max_length=ats_search.MAX_CHARS)
    html: str | None = None  # none: the tab did not load


def _ats_search_next(request: Request) -> AtsSearchToRead:
    """The next search to read, while a scan runs: none once the scan was blocked, or read as
    many as it may (applai.watch.ats_search)."""
    state = request.app.state
    scanner = state.scanner  # applai.pipeline.scanner.Scanner, or none
    try:
        profile = load_profile(state.data_dir)
    except ProfileError:  # nothing is read unscreened (applai.pipeline.scan)
        return AtsSearchToRead(query=None, url=None)
    with Session(state.engine) as session:
        scan = session.scalar(
            select(Scan)
            .where(Scan.user_id == LOCAL_USER_ID)
            .order_by(Scan.started_at.desc(), Scan.id.desc())
            .limit(1)
        )
        running = state.watch is not None and scanner is not None and scanner.status().running
        query = None
        if running and scan is not None and ats_search.BLOCKED not in scan.errors:
            now = utc(state.clock())
            query = ats_search.next_query(session, profile, now, scan.started_at, LOCAL_USER_ID)
    return AtsSearchToRead(query=query, url=query and ats_search.search_url(query))


@router.get("/ats-search")
def ats_search_asked(request: Request) -> AtsSearchToRead:
    """The Google site: search the extension reads next (applai.watch.ats_search)."""
    return _ats_search_next(request)


@router.post("/ats-search")
def ats_search_sent(
    body: AtsSearchSent, request: Request, later: BackgroundTasks
) -> AtsSearchToRead:
    """Make each ATS offer of a results page not known yet a new offer, screened, read and triaged
    in the background as the scan does, and keep the search read; a page that is not the results
    is recorded on the last scan, whose other searches then wait. Answers the next search."""
    state = request.app.state
    watch: Watch | None = state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    found = ats_search.read_results(body.html) if body.html is not None else None
    added: list[int] = []
    now = utc(state.clock())
    # Serialised: two posts of one page read the known offers in turn, and add each once.
    with SCAN_ERRORS_LOCK, Session(state.engine) as session, session.begin():
        if found is None:
            _last_scan_errors(session, [ats_search.BLOCKED])
        else:
            added = wttj.add_matches(session, found, now, source=ats_search.SOURCE)
            ats_search.record(session, LOCAL_USER_ID, body.query, now)
    later.add_task(_take_matches, state.engine, state.data_dir, watch, added, state.read_new_offer)
    return _ats_search_next(request)


class ApplyPageToRead(BaseModel):
    application_id: int
    url: str


def _waiting_apply_page(session: Session, application_id: int) -> Application:
    """An application waiting for its LinkedIn or JobTeaser offer's page; 404, or 409 once not,
    or by hand (applai.apply.by_hand)."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if (
        application.state != ApplicationState.CREATED
        or application.form_url is not None
        or application.form_url_error not in WAITING
        or application.by_hand_at is not None
    ):
        raise HTTPException(409, f"Application {application_id} is not waiting for a page.")
    return application


@router.get("/apply-links")
def apply_pages(request: Request) -> list[ApplyPageToRead]:
    """The LinkedIn, JobTeaser and Welcome to the Jungle offer pages whose Postuler link the
    extension is to fetch, once each: an answer, even a failure, ends the wait."""
    with Session(request.app.state.engine) as session:
        waiting = session.execute(
            select(Application, Offer)
            .join(Offer, Offer.id == Application.offer_id)
            .where(
                Application.user_id == LOCAL_USER_ID,
                Application.state == ApplicationState.CREATED,
                Application.form_url.is_(None),
                Application.form_url_error.in_(WAITING),
                Application.by_hand_at.is_(None),  # no agent reads its form (applai.apply.by_hand)
                Offer.closed_at.is_(None),  # the site closed it: its page has no link to use
            )
            .order_by(Application.id)
        )
        listed = [(a, o, a.form_url_error == GOOGLE_WAITING) for a, o in waiting]
        return [
            ApplyPageToRead(
                application_id=a.id, url=jobs_search_url(o.title, o.company) if search else o.url
            )
            for a, o, search in listed
            if search or on_linkedin(o.url) or on_jobteaser(o.url) or on_wttj_job(o.url)
        ]


def _search_waits(request: Request, application_id: int) -> bool:
    """Whether the page waited for is the Google Jobs search of a board's offer; 404, 409."""
    with Session(request.app.state.engine) as session:
        return _waiting_apply_page(session, application_id).form_url_error == GOOGLE_WAITING


def _waiting_search(session: Session, application_id: int) -> Application:
    application = _waiting_apply_page(session, application_id)
    if application.form_url_error != GOOGLE_WAITING:
        raise HTTPException(409, f"Application {application_id} is not waiting for a search.")
    return application


def _searched(request: Request, application_id: int, html: str | None) -> None:
    """Record the form found by a board's offer's Google Jobs search, or with none, or no page
    (html None), as without it (texts.capture.found_by_search). A URL pasted meanwhile is kept
    (409)."""
    engine, watch = request.app.state.engine, request.app.state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    with Session(engine) as session:
        offer = session.get_one(Offer, _waiting_search(session, application_id).offer_id)
    # Read and followed outside any session: a slow page holds no database lock.
    found, error = found_by_search(offer, html, watch.http)
    with Session(engine) as session:
        application = _waiting_search(session, application_id)
        application.form_url, application.form_url_error = found, error
        session.commit()


@router.post("/apply-links/{application_id}", status_code=204)
def apply_page_sent(
    application_id: int, body: PageSent, request: Request, later: BackgroundTasks
) -> None:
    """Record the form's URL found in an offer page's HTML, or why there is none."""
    if _search_waits(request, application_id):
        _searched(request, application_id, body.html)
        return _read_in_chrome(request, later, application_id)
    watch: Watch | None = request.app.state.watch
    with Session(request.app.state.engine) as session:
        offer = session.get_one(Offer, _waiting_apply_page(session, application_id).offer_id)
        offer_url = offer.url
        is_closed = closed.read_in_browser(
            session, offer, body.html, utc(request.app.state.clock())
        )
        session.commit()
    if is_closed:
        return  # the offer is closed on its site: no link is looked for, none is used
    find = (
        jobteaser_apply_url
        if on_jobteaser(offer_url)
        else wttj_apply_url
        if on_wttj_job(offer_url)
        else linkedin_apply_url
    )
    try:  # found and followed outside any session: a slow redirect holds no database lock
        found, error = landed(find(offer_url, body.html), watch and watch.http), None
    except FormNotFound as not_found:
        found, error = None, str(not_found)
    with Session(request.app.state.engine) as session:
        application = _waiting_apply_page(session, application_id)
        application.form_url, application.form_url_error = found, error
        session.commit()
    _read_in_chrome(request, later, application_id)


@router.post("/apply-links/{application_id}/failure", status_code=204)
def apply_page_failed(
    application_id: int, body: PageFailed, request: Request, later: BackgroundTasks
) -> None:
    """Record an offer page the extension could not fetch; a Google Jobs search that failed
    finds the form as without it."""
    if _search_waits(request, application_id):
        _searched(request, application_id, None)
        return _read_in_chrome(request, later, application_id)
    with Session(request.app.state.engine) as session:
        application = _waiting_apply_page(session, application_id)
        application.form_url_error = (
            f"page_http:{body.status}" if body.status else "page_not_read:NotFetched"
        )
        session.commit()
    _read_in_chrome(request, later, application_id)


def _read_in_chrome(request: Request, later: BackgroundTasks, application_id: int) -> None:
    """Once a route ended the form's URL step, start the form_reader agent in the background;
    not in the demo, nor without the watch, nor applAI's own address."""
    state = request.app.state
    if state.watch is None or state.address is None:
        return
    with Session(state.engine) as session:
        if not form_reader.to_read(session.get_one(Application, application_id)):
            return
    later.add_task(form_reader.read_in_chrome, state.engine, state.data_dir, state.watch.runner,
                   application_id, state.address, state.clock, state.draft)  # fmt: skip


# The states of a form filled once, which the candidate may ask to fill again.
FILL_AGAIN_STATES = (ApplicationState.FILLED, ApplicationState.REVIEWED,
                     ApplicationState.FORM_CHECKED, ApplicationState.VALIDATED)  # fmt: skip
# The states of a filled form waiting for final validation: it caps the filling agents.
TO_VALIDATE = (ApplicationState.FILLED, ApplicationState.REVIEWED, ApplicationState.FORM_CHECKED)
FORM_FILLER = "form_filler"  # the agent that fills in Chrome (applai.form.form_filler)


def fill_agent_waiting(application: Application) -> bool:
    """Whether the form_filler agent is to fill the application, whoever read its form (ADR
    0013): planned, and no failure since; answers_checked, or filled once and asked to fill
    again (FILL_AGAIN_STATES)."""
    return (
        (
            application.state == ApplicationState.ANSWERS_CHECKED
            or (application.state in FILL_AGAIN_STATES and application.fill_again_at is not None)
        )
        and application.fill_plan is not None
        and application.fill_error is None
        and not (application.copilot_at is not None and application.copilot_tab_id is None)
    )


class FillWait(BaseModel):
    """The cap a waiting fill stands behind: its setting, how many fill its room, its maximum."""

    cap: Literal["filling_agents_max", "final_validation_max"]
    count: int
    max: int


_Text = Annotated[str, Field(max_length=MAX_TEXT)]


def _fill_in_chrome(state: State) -> None:
    """Run the form_filler agent, in the background of an ask for the locks, on the first form
    whose fill is planned and that no run holds, within the caps of applai.settings; one per
    ask. Not in the demo, nor without the watch or applAI's address. A cap applAI cannot use
    stops that application with its code (fill_error); a form another run holds waits for the
    next ask."""
    from applai.form import form_filler  # imported here: it imports this module

    if state.watch is None or state.address is None:
        return
    runner: AgentRunner = state.watch.runner
    with Session(state.engine) as session:
        read = session.scalars(
            select(Application)
            .where(Application.user_id == LOCAL_USER_ID)
            .where(
                (Application.state == ApplicationState.ANSWERS_CHECKED)
                | Application.fill_again_at.is_not(None)
            )
            .order_by(Application.id)
        )
        waiting = [a.id for a in read if fill_agent_waiting(a)]
    for application_id in waiting:
        try:
            lock = runner.lock(FORM_FILLER, application_id=application_id)
        except AlreadyRunning:
            continue  # its run goes on: never two on one application
        started = False
        try:
            try:
                room = _room_for_a_filler(runner, state.engine, state.data_dir, application_id)
            except SettingsError:
                with Session(state.engine) as written, written.begin():
                    application = written.get_one(Application, application_id)
                    if fill_agent_waiting(application):
                        application.fill_error = form_filler.SETTINGS
                room = False
            if room:
                started = True  # the run holds the lock now, and releases it
                form_filler.fill_in_chrome(state.engine, state.data_dir, runner, application_id,
                                           state.address, lock, state.clock,
                                           state.draft)  # fmt: skip
        finally:
            if not started:
                lock.release()  # whatever raised: no lock leaks, the next ask retries
        return


def _room_for_a_filler(
    runner: AgentRunner, engine: Engine, data_dir: Path, application_id: int
) -> bool:
    """Whether one more form_filler run on the application, its lock held, stays within
    filling_agents_max runs and final_validation_max applications waiting for final
    validation, runs included; a fill again's own application is counted once. The locks
    are counted first: a run that ends in between has moved its application before."""
    held = runner.held(FORM_FILLER)
    with Session(engine) as session:
        filled = _to_validate(session, application_id)
    return _cap_reached(held - 1, filled, data_dir) is None


def _to_validate(session: Session, application_id: int | None) -> int:
    """How many applications wait for final validation, the one given not counted."""
    return (
        session.scalar(
            select(func.count())
            .select_from(Application)
            .where(Application.user_id == LOCAL_USER_ID, Application.state.in_(TO_VALIDATE))
            .where(Application.id != application_id)
        )
        or 0
    )


def _cap_reached(running: int, filled: int, data_dir: Path) -> FillWait | None:
    """The cap one more run would break, else None: running runs hold their locks, filled
    applications wait for final validation; a run counts on both, as _room_for_a_filler."""
    at_once, to_validate = filling_agents_max(data_dir), final_validation_max(data_dir)
    if running + 1 > at_once:
        return FillWait(cap="filling_agents_max", count=running, max=at_once)
    if running + 1 + filled > to_validate:
        return FillWait(cap="final_validation_max", count=running + filled, max=to_validate)
    return None


def fill_waits(session: Session, data_dir: Path, running: Mapping[int, str]) -> dict[int, FillWait]:
    """The cap each application waiting for its fill in Chrome stands behind, by id; none for
    one with room, one running, or when a setting is invalid (its fill_error says so)."""
    held = sum(1 for agent in running.values() if agent == FORM_FILLER)
    waiting = session.scalars(select(Application).where(Application.user_id == LOCAL_USER_ID))
    waits: dict[int, FillWait] = {}
    filled = _to_validate(session, None)
    for application in waiting:
        if not fill_agent_waiting(application) or running.get(application.id) == FORM_FILLER:
            continue
        own = application.state in TO_VALIDATE  # a fill again's own application counts once
        try:
            reached = _cap_reached(held, filled - own, data_dir)
        except SettingsError:
            continue
        if reached is not None:
            waits[application.id] = reached
    return waits


def form_filled(session: Session, application: Application) -> None:
    """Move an application whose form was just filled, in the caller's session: to filled; or,
    filled again, a form checked or validated back to reviewed, its ask ended and its old
    problems and send authorization dropped (ADR 0003). Counts the fill: Review keeps only the
    latest fill's result (applai.form.review_form). Raises TransitionError."""
    again = application.fill_again_at is not None
    application.fill_again_at = None
    application.fill_count += 1
    if not again:
        move(session, application, ApplicationState.FILLED, Actor.FILLING)
        return
    if application.state in (ApplicationState.FORM_CHECKED, ApplicationState.VALIDATED):
        move(session, application, ApplicationState.REVIEWED, Actor.FILLING)
    application.review_problems = application.review_error = None
    application.send_authorized_at = None


@router.post("/signed-in/{application_id}", status_code=204)
def signed_in(application_id: int, request: Request) -> None:
    """The tab a sign-in page kept shows no sign-in page any more: the capture or the fill it
    paused is served at once, a fill again as if the candidate asked again. Anything else, or a
    second report, changes nothing."""
    with Session(request.app.state.engine) as session:
        application = session.get(Application, application_id)
        if application is None or application.user_id != LOCAL_USER_ID:
            raise HTTPException(404, "no such application")
        if application.form_url_error == "form_sign_in_needed":
            application.form_url_error = application.form_failed_page = None
            application.form_failed_at = None
        if application.fill_error == "fill_sign_in_needed":
            application.fill_error = application.fill_failed_at = None  # as Retry does
        elif (
            application.fill_error == "fill_again_sign_in_needed"
            and application.state in FILL_AGAIN_STATES
        ):  # as the candidate's ask does (applai.api.form.fill_again)
            application.fill_again_at = utc(request.app.state.clock())
            application.fill_error = application.send_authorized_at = None
            fast_apply.stop(application, fast_apply.FILL_AGAIN)
        session.commit()


type SendReason = Literal["no_tab", "captcha", "no_button", "not_confirmed", "not_sent"]


class SendToDo(BaseModel):
    application_id: int
    url: str


class SendFailed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: SendReason


def _waiting_send(session: Session, application_id: int) -> Application:
    app = session.get(Application, application_id)
    if app is None or app.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if app.state != ApplicationState.VALIDATED or app.send_authorized_at is None:
        raise HTTPException(409, f"Application {application_id} is not authorized to send.")
    return app


@router.get("/sends")
def sends(request: Request) -> list[SendToDo]:
    """Validated applications with an active send authorization and form URL (ADR 0003)."""
    with Session(request.app.state.engine) as session:
        rows = session.scalars(
            select(Application)
            .where(
                Application.user_id == LOCAL_USER_ID,
                Application.state == ApplicationState.VALIDATED,
                Application.send_authorized_at.is_not(None),
                Application.form_url.is_not(None),
            )
            .order_by(Application.id)
        )
        return [SendToDo(application_id=a.id, url=a.form_url) for a in rows if a.form_url]


class FieldShown(BaseModel):
    """One field as the tab showed it just before the send (extension/forms.js readForm)."""

    model_config = ConfigDict(extra="forbid")
    label: str = Field(max_length=MAX_LABEL)
    value: _Text | list[_Text] | None = None
    file: str | None = Field(None, max_length=MAX_LABEL)


_SHOWN = TypeAdapter(Annotated[list[FieldShown], Field(max_length=MAX_FIELDS)])


class SendDone(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: Any = None  # read in the tab before the send (FieldShown); none: not read


class FieldsRead(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: list[FieldShown] = Field(max_length=MAX_FIELDS)


class CopilotSend(SendDone):
    read_error: bool = False


def parse_shown(raw: Any) -> list[dict[str, Any]] | None:
    if raw is not None:
        with suppress(ValidationError):
            return [field.model_dump() for field in _SHOWN.validate_python(raw)]
    return None


@router.post("/sends/{application_id}", status_code=204)
def send_done(
    application_id: int, request: Request, later: BackgroundTasks, body: SendDone | None = None
) -> None:
    """Record a form submitted and confirmed by the extension, moving validated -> sent, with
    what the candidate changed in the tab before (validation.record_send_corrections), and
    write it back to Notion, as after every send (ADR 0006). Fields that cannot be kept are
    not read: the send is recorded all the same."""
    shown = parse_shown(body.fields) if body is not None else None
    state = request.app.state
    with Session(state.engine) as session, session.begin():
        application = _waiting_send(session, application_id)
        try:
            validation.mark_sent(session, LOCAL_USER_ID, application_id)
        except TransitionError as error:
            raise HTTPException(409, str(error)) from None
        validation.record_send_corrections(session, application, shown)
    later.add_task(
        validation.write_sent_in_background, state.engine, state.data_dir, application_id
    )


@router.post("/sends/{application_id}/failure", status_code=204)
def send_failed(application_id: int, body: SendFailed, request: Request) -> None:
    """Record a send failure and clear send_authorized_at so it is never retried blindly."""
    with Session(request.app.state.engine) as session, session.begin():
        app = _waiting_send(session, application_id)
        app.send_authorized_at = None
        app.send_error = f"send_{body.reason}"


# Final validation lifts the lock (ADR 0011): the send path is then the extension's (ADR 0003).
_LIFTED = (ApplicationState.VALIDATED, *ENDED_STATES)
LOCK_FAILED, TAB_LEFT = filling.LOCK_FAILED, form_reader.TAB_LEFT


class LockedTab(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tab_id: int = Field(ge=0)  # Chrome's tab id


class Lock(BaseModel):
    application_id: int
    tab_id: int
    set: bool  # the extension reported it set
    send: Literal["candidate"] | None = None  # copilot: the candidate sends in this tab
    group_tab_id: int | None = None  # blank tab of a copilot agent's group
    hosts: list[str] | None = None  # copilot, while an agent works in the tab: its allowed hosts
    # The application's allowed hosts, where a « Postuler » link may open the form (lock.js)
    allowed_hosts: list[str] | None = None
    working: Literal[True] | None = None  # copilot: an agent reads or fills in the tab
    copilot: Literal[True] | None = None  # the candidate's tab, not one in its agent's group


class LockFailure(LockedTab):
    reason: Literal["left_site"] | None = None  # copilot: the tab left the lock's hosts


class LockStatus(BaseModel):
    status: Literal["pending", "set", "failed", "lifted"]
    tab_id: int | None
    # Lifted and sent or dropped: the extension closes the tab, if still on these hosts.
    ended: Literal[True] | None = None
    hosts: list[str] | None = None


def _lifted(app: Application) -> bool:
    """Whether final validation lifted the application's lock; a validated form the agent is
    asked to fill again is locked again, in its new tab (applai.form.form_filler)."""
    again = app.fill_again_at is not None
    return app.state in _LIFTED and not (app.state == ApplicationState.VALIDATED and again)


def _locked(session: Session, application_id: int, tab_id: int | None = None) -> Application:
    """The application, below final validation, and locking tab_id when it is given."""
    app = session.get(Application, application_id)
    if app is None or app.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if _lifted(app):
        raise HTTPException(409, f"Application {application_id} is past final validation.")
    if tab_id is not None and app.lock_tab != tab_id:
        raise HTTPException(409, f"Tab {tab_id} is not application {application_id}'s lock.")
    return app


def _send_mode(app: Application) -> Literal["candidate"] | None:
    ready = app.state == ApplicationState.FILLED or app.copilot_by_hand_at is not None
    return "candidate" if app.copilot_at and app.fill_again_at is None and ready else None


_IN_TAB = (form_reader.AGENT, FORM_FILLER)  # the agents that work in a copilot tab


def _running(request: Request) -> dict[int, str]:
    watch: Watch | None = request.app.state.watch
    return watch.runner.running() if watch is not None else {}


def _working(app: Application, running: Mapping[int, str]) -> bool:
    """Whether form_reader or form_filler works in the copilot application's locked tab."""
    in_tab = app.copilot_tab_id is not None and app.lock_tab == app.copilot_tab_id
    return in_tab and running.get(app.id) in _IN_TAB


def _hosts(session: Session, app: Application, running: Mapping[int, str]) -> list[str] | None:
    """The hosts the agent working in a copilot application's tab may be on, else None."""
    if not _working(app, running):
        return None
    try:
        return allowed_hosts(app.form_url, session.get_one(Offer, app.offer_id).url, True)
    except ValueError:  # no hook ran with them either
        return None


def _allowed_hosts(session: Session, app: Application) -> list[str] | None:
    """The hosts the application's agents are held to (applai.chrome.hook), else None."""
    try:
        offer_url = session.get_one(Offer, app.offer_id).url
        return allowed_hosts(app.form_url, offer_url, app.copilot_at is not None)
    except ValueError:  # a URL that is not a web page's: no host
        return None


@router.get("/locks", response_model=list[Lock], response_model_exclude_none=True)
def locks(request: Request, later: BackgroundTasks) -> list[Lock]:
    """The filling agents' tabs the extension locks against sending, below final validation.
    This ask, each minute and before each send, then starts the form_filler agent: after the
    answer, which a start that fails never changes (_fill_in_chrome)."""
    group_tabs: dict[int, int] = request.app.state.copilot_group_tabs
    running = _running(request)
    with Session(request.app.state.engine) as session:
        rows = session.scalars(
            select(Application)
            .where(Application.user_id == LOCAL_USER_ID, Application.lock_tab.is_not(None))
            .order_by(Application.id)
        )
        listed = [
            Lock(
                application_id=a.id,
                tab_id=a.lock_tab,
                set=a.lock_set_at is not None,
                send=_send_mode(a),
                group_tab_id=group_tabs.get(a.id) if a.copilot_tab_id is not None else None,
                hosts=_hosts(session, a, running),
                allowed_hosts=_allowed_hosts(session, a),
                working=_working(a, running) or None,
                copilot=a.copilot_at is not None or None,
            )
            for a in rows
            if a.lock_tab is not None and not _lifted(a)
        ]
    later.add_task(_fill_in_chrome, request.app.state)
    return listed


@router.get("/locks/{application_id}", response_model_exclude_unset=True)
def lock_status(application_id: int, request: Request) -> LockStatus:
    """For the filling agent's hook (applai.chrome.hook): whether its tab is locked yet, its lock
    failed (the agent stops), or final validation lifted it (the agent may act no more). For
    the extension: once sent or dropped, the application ended, with the hosts its agents
    were held to (none when its URL is not a web page's)."""
    with Session(request.app.state.engine) as session:
        app = session.get(Application, application_id)
        if app is None or app.user_id != LOCAL_USER_ID:
            raise HTTPException(404, "no such application")
        if app.state in ENDED_STATES:  # the extension closes the tab
            hosts = _allowed_hosts(session, app) or []
            return LockStatus(status="lifted", tab_id=None, ended=True, hosts=hosts)
        if _lifted(app):
            return LockStatus(status="lifted", tab_id=None)
        if app.fill_error in (LOCK_FAILED, TAB_LEFT):
            return LockStatus(status="failed", tab_id=None)
        status = "set" if app.lock_set_at is not None else "pending"
        return LockStatus(status=status, tab_id=app.lock_tab)


@router.post("/locks/{application_id}", status_code=204)
def lock_tab(application_id: int, body: LockedTab, request: Request) -> None:
    """The hook's report of the tab its agent works in: replaces any earlier run's (keeping
    lock_set_at when the same tab stays locked), and clears an earlier lock's failure."""
    with Session(request.app.state.engine) as session, session.begin():
        app = _locked(session, application_id)
        if app.copilot_at is not None and app.copilot_tab_id != body.tab_id:
            raise HTTPException(
                409, f"Tab {body.tab_id} is not application {application_id}'s copilot tab."
            )
        if app.lock_tab != body.tab_id:
            app.lock_tab, app.lock_set_at = body.tab_id, None
        if app.fill_error in (LOCK_FAILED, TAB_LEFT):
            app.fill_error = None
    request.app.state.copilot_group_tabs.pop(application_id, None)


@router.post("/locks/{application_id}/group", status_code=204)
def lock_group(application_id: int, body: LockedTab, request: Request) -> None:
    """The hook's report of the blank tab in a copilot agent's group, so the extension can move
    the candidate's tab into it."""
    with Session(request.app.state.engine) as session:
        app = _locked(session, application_id)
        if app.copilot_tab_id is None:
            raise HTTPException(409, f"Application {application_id} has no copilot tab.")
    request.app.state.copilot_group_tabs[application_id] = body.tab_id


@router.post("/locks/{application_id}/set", status_code=204)
def lock_set(application_id: int, body: LockedTab, request: Request) -> None:
    """The extension guards the tab, in its page and after each navigation."""
    with Session(request.app.state.engine) as session, session.begin():
        app = _locked(session, application_id, body.tab_id)
        app.lock_set_at = app.lock_set_at or utc(request.app.state.clock())


@router.post("/locks/{application_id}/failure", status_code=204)
def lock_failed(application_id: int, body: LockFailure, request: Request) -> None:
    """The extension could not lock the tab (gone, or its page not scriptable): the lock ends,
    the failure shows on the application and its agent is stopped (applai.chrome.hook); the
    state stays. Only the next agent's tab clears it (lock_tab). left_site: a copilot tab an
    agent works in left its hosts (409 otherwise); it ends the same, and the tab is kept."""
    running = _running(request)
    with Session(request.app.state.engine) as session, session.begin():
        app = _locked(session, application_id, body.tab_id)
        left = body.reason == "left_site"
        if left and not _working(app, running):
            raise HTTPException(409, f"No agent works in application {application_id}'s tab.")
        app.lock_tab = app.lock_set_at = None
        app.fill_error = TAB_LEFT if left else LOCK_FAILED
        closed = not left and app.copilot_at is not None and app.copilot_tab_id == body.tab_id
        if closed:
            app.copilot_tab_id = None
        if (left or closed) and app.state == ApplicationState.CREATED:
            app.form_agent_error = app.form_agent_error or "form_agent_failed"
    request.app.state.copilot_group_tabs.pop(application_id, None)


class TabsOpen(BaseModel):
    urls: list[Annotated[str, Field(max_length=MAX_URL)]] = Field(max_length=MAX_TABS)


@router.post("/tabs", status_code=204)
def tabs_open(body: TabsOpen, request: Request) -> None:
    """Keep the URLs of the tabs of the extension's group, and when they were posted. A post
    refused keeps the previous ones, which expire CONNECTED_FOR after their own post."""
    request.app.state.tabs_posted = (request.app.state.clock(), body.urls)


def open_tabs(request: Request) -> list[str] | None:
    """The URLs of the tabs of the extension's group, none when it has not posted them within
    CONNECTED_FOR."""
    posted: tuple[datetime, list[str]] | None = request.app.state.tabs_posted
    if posted is None or request.app.state.clock() - posted[0] > CONNECTED_FOR:
        return None
    return posted[1]


@router.get("/status")
def status(request: Request) -> BrowserStatus:
    """Whether the extension asked for pages lately, for Réglages."""
    asked: datetime | None = request.app.state.extension_asked_at
    if asked is None:
        return BrowserStatus(connected=False, last_asked_at=None)
    return BrowserStatus(connected=is_connected(request), last_asked_at=asked.astimezone(UTC))


def is_connected(request: Request) -> bool:
    """Whether the extension asked for its pages within CONNECTED_FOR."""
    asked: datetime | None = request.app.state.extension_asked_at
    return asked is not None and request.app.state.clock() - asked <= CONNECTED_FOR
