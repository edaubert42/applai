"""JobTeaser's and Google's pages and the applications' forms, read by the ApplAI extension in
the candidate's own Chrome (ADR 0005).

Those sites refuse ApplAI's requests, so the scan leaves their offers new (EXTENSION_SITES in
applai.details). Every minute the extension (extension/) asks for them, fetches each page with
the browser's session and sends its HTML back. Only the extension's origin reaches the pages
routes (applai.app.SameOriginWrites). Each offer is screened first, as the scan screens it;
without the profile none is listed. A page received describes its offer as a page read over
HTTP would, then the offer is triaged in the background, not at the next scan. A page that
fails, reported by the extension or with no text, is asked for again only once the next scan
has started (a failure during a scan waits for the following one); after MAX_PAGE_FAILURES
the offer is described from its alert's fields, then triaged.

LinkedIn and JobTeaser: an accepted offer's application has no form URL, its error says it waits
for its page (applai.capture). It is listed for the extension (GET /apply-links), which fetches
the offer page with the browser's session, clicking nothing, and sends back its HTML, or a
failure. Code takes the form's URL from the page's Postuler link, or records an error asking
the candidate to paste one. One answer ends the wait, never asked again; a URL pasted meanwhile
is kept (409). A board's offer waiting for its Google Jobs search (google_waiting) is listed
with that search's URL, read in a tab: its card's employer or ATS link is the form; with none,
or a failure, the form is found as without the search (applai.capture).

An offer page that holds no form URL (applai.capture.CLICKED) is listed too (GET /clicks): the
extension opens it, clicks its « Postuler » once, never a submit, and sends back where it landed,
stored as the form's URL as a pasted one is, or why it found none (click_no_form,
click_sign_in_needed). Same rules: one answer ends the wait, a URL pasted meanwhile is kept.
After click_no_form, the form_reader agent opens the offer page and clicks it (applai.form_reader).

Form capture: an application created with its form's URL (applai.capture) and no fields is
listed for the extension, which opens the form in a tab, lists its controls without filling
anything and sends them back; the application moves to form_captured, and is drafted in the
background (applai.drafting). With no control, it sends the page's text, and the form_capture
agent reads the fields in it (applai.capture.read_fields). A form that fails is asked for again
only after the next scan; after MAX_FORM_FAILURES its URL is dropped and the candidate pastes
one, which counts from zero again; a form not read keeps its URL and is not asked for again. A
form outside the extension's list, not read, or behind a LinkedIn page with no link is read once
by the form_reader agent in Chrome, started by the route that stopped it (applai.form_reader).
A form that shows no field is not counted: its URL stays, the
error shows at once, and it is not asked for again until the candidate pastes another. A
sign-in page (extension/pages.js) is not counted: its tab is kept, the URL stays, and the error
asks the candidate to sign in. Once that tab shows no sign-in page, the extension reports it
(signed_in) and the form is served at once.
A form spread over pages at one URL is posted page by page, each field stored with its page;
indices count across pages. Page 1 moves it to form_captured; while it stays there, a page code
fills alone (applai.filling.by_code_only) is planned by code and served as a fill, and the next
page may be posted. The first page that is not stops: it is drafted, then the gate runs; each
page after it is planned by Filling, unless it asks what the gate did not check: then it moves
back to form_captured, is drafted alone and goes through its own gate (applai.drafting.
gate_page), and no page is posted again. A page posted again replaces it, unless drafting
reads it or a later page's fields would move.
A later page that fails or is refused keeps the URL, the pages read and the state; its
form_url_error clears when that page (form_failed_page) is posted, or at the answers gate
(applai.correct), past which a stored page is not posted again.
The pages also list the triaged offers the candidate asked to read again (applai.reread); the
page received for one is read for its text, and the offer is triaged again in the background.
An ask the extension leaves unanswered for REREAD_WITHIN ends when the pages are listed.
Once a day the pages also list each waiting offer of LinkedIn and of the extension's sites
(applai.closed.due_in_browser). The page received is checked for a closed offer as check_closed
does; a failure is recorded on the offer, which is asked for again 24 hours later. The apply
page of an accepted offer (GET /apply-links) is checked too, and a closed offer is not listed
again, nor its link used.

Filling: an answers_checked application with a fill plan (applai.filling) is listed with its
actions; the extension fetches the files they attach, fills the form without sending it,
then sends back each field's state and a screenshot, and the application moves to filled. A
fill that fails is kept as its fill_error, and asked for again only after the next scan; at a
sign-in page, also once the extension reports the candidate signed in, or at Retry. A form read
in Chrome is never listed: the form_filler agent fills it, started by that ask (applai.form_filler).
A form read page by page is served its last page stored; the extension fills it, turns it
(extension/pages.js) and reports it: the state stays and the next page is listed in the forms,
from that page's tab. The page it does not turn, its final page, moves it to filled from
answers_checked; from form_captured it is drafted, then served again once planned.
Fill again, « Reprendre la candidature »: a form filled once is listed again (again: true), with
the same plan, from the candidate's ask (POST /api/applications/{id}/fill-again) until the
extension reports it. Its tab, if still open in the ApplAI group, is made active and nothing is
filled (brought-forward), and the state and the problems stay; else the form is filled in a
new tab, made active once filled. Its send authorization is cleared at the ask, and fast apply
ends (fill_again, applai.fast_apply): the candidate authorizes that send. The form filled
again is reviewed again, its old problems dropped, and a form checked or validated moves back
to reviewed: the candidate checks it again first. A fill again that fails is kept as its
fill_error, and listed again only at the candidate's next ask, or, at a sign-in page, once the
candidate signed in.

Send lock (ADR 0011): a filling agent's hook (applai.chrome_hook) posts the tab its agent opened
for an application; the extension lists the tabs (GET /locks), locks each against sending and
reports it set, or failed: the lock then ends, the application shows fill_lock_failed in its
state, and the hook stops the agent. The next agent's tab replaces the lock and clears the
failure. Final validation lifts the lock: the tab is no longer listed, and sends as any other;
a validated form the agent is asked to fill again is locked again, in its new tab.

Tabs: each minute the extension posts the URLs of the tabs of its ApplAI group, no other tab;
Applications shows whether each filled form's tab is open (applai.applications). Without a
post within CONNECTED_FOR the answer is unknown, not closed. An agent's tab is in no such group:
it shows open while its lock stands, closed once the extension reports the lock failed.
"""

import base64
import json
import mimetypes
import re
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai import closed, details, fast_apply, form_reader, notion, reread, validation
from applai.agents import AgentRunner, AlreadyRunning
from applai.applications import FORM_FILLER, TO_VALIDATE, FillWait, fill_agent_waiting
from applai.capture import (
    CLICKED,
    GOOGLE_WAITING,
    MAX_FIELDS,
    MAX_LABEL,
    WAITING,
    FormField,
    FormNotFound,
    found_by_search,
    jobteaser_apply_url,
    landed,
    linkedin_apply_url,
    read_fields,
    without_captcha,
)
from applai.details import (
    MAX_PAGE_FAILURES,
    PageError,
    describe_offer,
    on_jobteaser,
    on_linkedin,
    read_by_extension,
)
from applai.drafting import Fields as _Fields
from applai.drafting import draft_in_background, drafted_fields, gate_page
from applai.drafting import last_page as _last_page
from applai.drafting import page_range as _page_range
from applai.filling import FillAction, Slot, by_code, by_code_only, file_path
from applai.google import describe_google_offer, jobs_search_url, on_google
from applai.models import LOCAL_USER_ID, Application, Offer, OfferOrigin, OfferState, Scan
from applai.orchestrator import Actor, ApplicationState, TransitionError, move
from applai.profile import Profile, ProfileError, load_profile
from applai.review_form import review_in_background
from applai.scan import Clock, Watch
from applai.screening import screen_offer
from applai.settings import SettingsError, filling_agents_max, final_validation_max
from applai.triage import retriage_offer, triage_offer

CONNECTED_FOR = timedelta(minutes=5)  # after the extension's last ask
MAX_FORM_FAILURES = 2
MAX_TEXT = 20_000  # characters of a form page's text, as extension/forms.js keeps them
MAX_URL = 4096  # characters of a tab's URL
MAX_TABS = 500  # tabs posted at once
# Why a form was not read, as the extension reports it, in the error the dashboard shows.
MAX_SCREENSHOT = 20_000_000  # characters of base64: a full page's PNG
# Why a form was not filled, as the extension reports it, in the error the dashboard shows.
EXTENSION_HEADER = "X-ApplAI-Extension"
EXTENSION_MANIFEST = Path(__file__).resolve().parents[2] / "extension" / "manifest.json"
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


def _record_extension_version(request: Request) -> None:
    """Remember X-ApplAI-Extension on extension routes, never on /api/browser/status."""
    if request.url.path != f"{router.prefix}/status":
        request.app.state.extension_version = request.headers.get(EXTENSION_HEADER)


router = APIRouter(prefix="/api/browser", dependencies=[Depends(_record_extension_version)])


class PageToRead(BaseModel):
    offer_id: int
    url: str


class PageSent(BaseModel):
    html: str


class PageFailed(BaseModel):
    status: int | None = Field(None, ge=100, le=599)  # the page's; none: it was not fetched


class FormToRead(BaseModel):
    application_id: int
    url: str
    page: int | None = None  # a form read page by page: the next page, once the last is turned


class FormSent(BaseModel):
    fields: list[FormField] = Field(max_length=MAX_FIELDS)  # none: read from text, if sent
    text: str | None = Field(None, max_length=MAX_TEXT)  # the page's visible text
    page: int | None = Field(None, ge=1, le=MAX_FIELDS)  # none: the whole form at once

    @field_validator("fields")
    @classmethod
    def _without_captcha(cls, fields: list[FormField]) -> list[FormField]:
        return without_captcha(fields)


class FormFailed(BaseModel):
    # sign_in_needed: a sign-in page (extension/pages.js); ApplAI never signs in
    reason: Literal["not_allowed", "not_loaded", "not_read", "sign_in_needed"]
    page: int | None = Field(None, ge=1, le=MAX_FIELDS)


class BrowserStatus(BaseModel):
    connected: bool  # the extension asked within CONNECTED_FOR
    last_asked_at: datetime | None


def _waiting(offer: Offer, last_scan: datetime | None) -> bool:
    """New, read by the extension, and not failed since the last scan started."""
    failed = offer.page_failed_at
    return (
        offer.user_id == LOCAL_USER_ID
        and offer.state == OfferState.NEW
        and offer.origin != OfferOrigin.OLD_WORKFLOW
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
    except ProfileError:  # nothing is read unscreened (applai.scan)
        return []
    with Session(request.app.state.engine) as session:
        last_scan = _last_scan(session)
        reread.expire(session, utc(request.app.state.clock()))
        new = session.scalars(select(Offer).where(Offer.state == OfferState.NEW).order_by(Offer.id))
        listed = [o for o in new if _waiting(o, last_scan)]
        waiting = [o for o in listed if not screen_offer(session, o, profile)]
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
        raise HTTPException(503, "The watch is off: ApplAI was started without it.")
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
        if screen_offer(session, offer, profile):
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
        raise HTTPException(503, "The watch is off: ApplAI was started without it.")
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
    describe the offer from its alert's fields. Whether it was described."""
    offer.detail_error = error
    offer.page_failures += 1
    offer.page_failed_at = utc(now)
    offer.detail_failed_at = offer.page_failed_at
    if offer.page_failures < MAX_PAGE_FAILURES:
        return False
    details.describe_from_alert(session, offer)
    return True


def _triage(engine: Engine, data_dir: Path, runner: AgentRunner, offer_id: int) -> None:
    """Triage the offer; a failure, recorded in its trace, leaves it described for the scan.
    An offer a scan is triaging already is left to it (AlreadyRunning)."""
    with suppress(Exception):
        triage_offer(runner, engine, offer_id, load_profile(data_dir))


class ApplyPageToRead(BaseModel):
    application_id: int
    url: str


def _waiting_apply_page(session: Session, application_id: int) -> Application:
    """An application waiting for its LinkedIn or JobTeaser offer's page; 404, or 409 once not."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if (
        application.state != ApplicationState.CREATED
        or application.form_url is not None
        or application.form_url_error not in WAITING
    ):
        raise HTTPException(409, f"Application {application_id} is not waiting for a page.")
    return application


@router.get("/apply-links")
def apply_pages(request: Request) -> list[ApplyPageToRead]:
    """The LinkedIn and JobTeaser offer pages whose Postuler link the extension is to fetch, once
    each: an answer, even a failure, ends the wait."""
    with Session(request.app.state.engine) as session:
        waiting = session.execute(
            select(Application, Offer)
            .join(Offer, Offer.id == Application.offer_id)
            .where(
                Application.user_id == LOCAL_USER_ID,
                Application.state == ApplicationState.CREATED,
                Application.form_url.is_(None),
                Application.form_url_error.in_(WAITING),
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
            if search or on_linkedin(o.url) or on_jobteaser(o.url)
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
    (html None), as without it (applai.capture.found_by_search). A URL pasted meanwhile is kept
    (409)."""
    engine, watch = request.app.state.engine, request.app.state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: ApplAI was started without it.")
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
        return _searched(request, application_id, body.html)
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
    find = jobteaser_apply_url if on_jobteaser(offer_url) else linkedin_apply_url
    try:  # found and followed outside any session: a slow redirect holds no database lock
        found, error = landed(find(offer_url, body.html), watch and watch.http), None
    except FormNotFound as not_found:
        found, error = None, str(not_found)
    with Session(request.app.state.engine) as session:
        application = _waiting_apply_page(session, application_id)
        application.form_url, application.form_url_error = found, error
        session.commit()
    _read_in_chrome(request, later, application_id)  # a LinkedIn page with no link


@router.post("/apply-links/{application_id}/failure", status_code=204)
def apply_page_failed(application_id: int, body: PageFailed, request: Request) -> None:
    """Record an offer page the extension could not fetch; a Google Jobs search that failed
    finds the form as without it."""
    if _search_waits(request, application_id):
        return _searched(request, application_id, None)
    with Session(request.app.state.engine) as session:
        application = _waiting_apply_page(session, application_id)
        application.form_url_error = (
            f"page_http:{body.status}" if body.status else "page_not_read:NotFetched"
        )
        session.commit()


class ClickSent(BaseModel):
    url: str = Field(max_length=MAX_URL)  # where the click landed, after its redirects

    @field_validator("url")
    @classmethod
    def _http(cls, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("a landing is an http(s) URL")
        return url


class ClickFailed(BaseModel):
    # no_form: nothing to click, or nothing opened; sign_in_needed: it landed on a sign-in page
    reason: Literal["no_form", "sign_in_needed", "not_loaded", "not_read"]


def _waiting_click(session: Session, application_id: int) -> Application:
    """An application waiting for its offer page's « Postuler » click; 404, or 409 once not."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if (
        application.state != ApplicationState.CREATED
        or application.form_url is not None
        or application.form_url_error not in CLICKED
    ):
        raise HTTPException(409, f"Application {application_id} is not waiting for a click.")
    return application


@router.get("/clicks")
def click_pages(request: Request) -> list[ApplyPageToRead]:
    """The offer pages with no form URL whose « Postuler » the extension is to click, once each:
    an answer, even a failure, ends the wait. The extension opens only its manifest's hosts."""
    with Session(request.app.state.engine) as session:
        waiting = session.execute(
            select(Application.id, Offer.url)
            .join(Offer, Offer.id == Application.offer_id)
            .where(
                Application.user_id == LOCAL_USER_ID,
                Application.state == ApplicationState.CREATED,
                Application.form_url.is_(None),
                Application.form_url_error.in_(CLICKED),
                Offer.closed_at.is_(None),  # the site closed it: nothing to apply to
            )
            .order_by(Application.id)
        )
        return [ApplyPageToRead(application_id=id, url=url) for id, url in waiting]


@router.post("/clicks/{application_id}", status_code=204)
def click_landed(application_id: int, body: ClickSent, request: Request) -> None:
    """Record where the click landed as the form's URL, after its HTTP redirects (landed)."""
    watch: Watch | None = request.app.state.watch
    with Session(request.app.state.engine) as session:
        _waiting_click(session, application_id)  # refused before the URL is followed
    url = landed(body.url, watch and watch.http)  # outside any session: no lock held
    with Session(request.app.state.engine) as session:
        application = _waiting_click(session, application_id)
        application.form_url, application.form_url_error = url, None
        session.commit()


@router.post("/clicks/{application_id}/failure", status_code=204)
def click_failed(
    application_id: int, body: ClickFailed, request: Request, later: BackgroundTasks
) -> None:
    """Record a click that found no form: the candidate pastes its URL. A click that stayed on
    the offer's page (no_form), whose form may open in the page, starts the form_reader."""
    with Session(request.app.state.engine) as session:
        application = _waiting_click(session, application_id)
        reason = body.reason
        clicked = reason in ("no_form", "sign_in_needed")
        application.form_url_error = f"click_{reason}" if clicked else f"page_not_read:{reason}"
        session.commit()
    _read_in_chrome(request, later, application_id)


def _form_waiting(application: Application, last_scan: datetime | None) -> bool:
    """Created, with a form's URL and no fields, allowed, and not failed since the last scan
    started."""
    failed = application.form_failed_at
    return (
        application.user_id == LOCAL_USER_ID
        and application.state == ApplicationState.CREATED
        and application.form_url is not None
        and application.form_fields is None
        and application.form_url_error not in ("form_not_allowed", "form_not_read", "form_no_field")
        and (failed is None or (last_scan is not None and last_scan > failed))
    )


@router.get("/forms", response_model_exclude_none=True)  # a form's first read: no page
def forms(request: Request) -> list[FormToRead]:
    """The forms waiting for the extension, and the next page of those read page by page."""
    with Session(request.app.state.engine) as session:
        last_scan = _last_scan(session)
        waiting = session.scalars(
            select(Application)
            .where(Application.state.in_([ApplicationState.CREATED, *_PAGED_STATES]))
            .order_by(Application.id)
        )
        return [
            FormToRead(application_id=a.id, url=a.form_url, page=_next_page(a, last_scan))
            for a in waiting
            if a.form_url is not None
            and (_form_waiting(a, last_scan) or _next_page(a, last_scan) is not None)
        ]


# Where a form read page by page is filled and turned, before and after the answers gate.
_PAGED_STATES = (ApplicationState.FORM_CAPTURED, ApplicationState.ANSWERS_CHECKED)


def _turned(application: Application) -> bool:
    """Whether the extension filled and turned the last page stored of a form read page by
    page: it reported that page's fields, and it was not the final page."""
    fields = application.fields_to_fill  # as filled_fields counts them
    last = _last_page(fields)
    if application.state not in _PAGED_STATES or last is None:
        return False
    on = _page_range(fields, last)
    return any(entry["field"] in on for entry in application.filled_fields or [])


def _next_page(application: Application, last_scan: datetime | None) -> int | None:
    """The page after a turned one, unless reading it failed since the last scan started."""
    failed = application.form_failed_at
    if not _turned(application) or (failed is not None and not (last_scan and last_scan > failed)):
        return None
    page = (_last_page(application.form_fields) or 0) + 1
    return page if _page_waiting(application, page) else None


@router.post("/forms/{application_id}", status_code=204)
def form_sent(
    application_id: int, body: FormSent, request: Request, later: BackgroundTasks
) -> None:
    """Store a waiting application's fields and move it to form_captured, then draft it in
    the background with the watch's runner (applai.drafting). With no fields and the page's
    text, the form_capture agent reads them in the text; none found is a failure, as are fields
    holding a password: a sign-in page, recorded as sign_in_needed, never stored. A page
    code fills alone is planned, not drafted; a page after the answers gate is planned by
    Filling (applai.filling.plan_fill), unless it asks what the gate did not check: then it
    moves back to form_captured, to be drafted alone."""
    state = request.app.state
    engine, watch, page = state.engine, state.watch, body.page
    fields, reason, draft, plan = body.fields, "no_field", True, False
    if not fields and body.text and watch is not None:
        with Session(engine) as session:  # refused before the model is called
            _waiting_form(session, application_id, page)
        try:  # no session is held while the agent runs
            fields = read_fields(watch.runner, engine, application_id, body.text)
        except Exception:  # in the trace; a 500 would open the form again every minute
            reason = "not_read"
    if any(field.type == "password" for field in fields):  # a sign-in page: ApplAI never signs in
        fields, reason = [], "sign_in_needed"
    with Session(engine) as session:
        application = _waiting_form(session, application_id, page)
        captured = application.state != ApplicationState.CREATED  # a later page, or again
        # A field outside a section is stored without one, as fields captured before sections.
        stored = [field.model_dump(exclude_none=True) for field in fields]
        posted = [{**field, "page": page} for field in stored]
        refused = None
        if not fields:
            _form_failed(application, reason, state.clock(), page)
        elif page is None:  # page 1 clears a sign-in page's error below (_store_page)
            application.form_fields = stored
            application.form_url_error = None
        elif application.state == ApplicationState.ANSWERS_CHECKED:
            # The page after the last (_page_waiting); not served until planned again.
            _clear_page_error(application, page)
            application.form_fields = [*(application.form_fields or []), *posted]
            application.fill_plan = application.fill_failed_at = None
            questions, letter = drafted_fields(posted)
            asks = bool(questions) or letter is not None
            # A page that asks what the gate did not check moves back to form_captured below,
            # for its own gate (applai.drafting.gate_page); else Filling plans the form again.
            draft, plan, captured = asks, not asks, not asks
        elif _moves_later_pages(application.form_fields or [], posted, page):
            refused = "page_changed", f"Page {page} would move the fields of the pages after it."
        else:
            draft = _store_page(application, posted, page, state.data_dir)
        if refused is not None:  # shown on the row until that page is posted
            _form_failed(application, refused[0], state.clock(), page)
            session.commit()
            raise HTTPException(409, refused[1])
        if fields and not captured:
            try:
                move(session, application, ApplicationState.FORM_CAPTURED, Actor.FORM_CAPTURE)
            except TransitionError as error:  # another post moved it meanwhile
                raise HTTPException(409, str(error)) from None
        session.commit()
    if fields and draft and watch is not None:
        later.add_task(draft_in_background, state.engine, state.data_dir, watch.runner,
                       application_id)  # fmt: skip
    if plan and watch is not None:
        later.add_task(state.plan_fill, engine, state.data_dir, watch.runner, application_id,
                       state.clock)  # fmt: skip
    if not fields:
        _read_in_chrome(request, later, application_id)


@router.post("/forms/{application_id}/failure", status_code=204)
def form_failed(
    application_id: int, body: FormFailed, request: Request, later: BackgroundTasks
) -> None:
    """Record a form, or a page of it, the extension could not read."""
    with Session(request.app.state.engine) as session:
        application = _waiting_form(session, application_id, body.page)
        _form_failed(application, body.reason, request.app.state.clock(), body.page)
        session.commit()
    _read_in_chrome(request, later, application_id)


def _read_in_chrome(request: Request, later: BackgroundTasks, application_id: int) -> None:
    """Once a route stopped form capture where the form_reader agent reads the form, start it
    in the background; not in the demo, nor without the watch, nor ApplAI's own address."""
    state = request.app.state
    if state.watch is None or state.address is None:
        return
    with Session(state.engine) as session:
        if not form_reader.stopped(session.get_one(Application, application_id)):
            return
    later.add_task(form_reader.read_in_chrome, state.engine, state.data_dir, state.watch.runner,
                   application_id, state.address, state.clock)  # fmt: skip


def _waiting_form(session: Session, application_id: int, page: int | None) -> Application:
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    first = page in (None, 1) and _form_waiting(application, _last_scan(session))
    reopened = gate_page(session, application) is not None  # no page is posted again past a gate
    if reopened or (not first and not _page_waiting(application, page)):
        raise HTTPException(409, f"Application {application_id} is not waiting for this form.")
    return application


def _page_waiting(application: Application, page: int | None) -> bool:
    """form_captured page by page: a page before the last, or, when code fills the last page
    alone, that one or the next. A last page that waits for drafting is not replaced.
    answers_checked: the page after the last, once the pages before it are planned."""
    last = _last_page(application.form_fields)
    if application.user_id != LOCAL_USER_ID or page is None or last is None:
        return False
    if application.state == ApplicationState.ANSWERS_CHECKED:
        return page == last + 1 and application.fill_plan is not None
    return application.state == ApplicationState.FORM_CAPTURED and (
        page < last or (page <= last + 1 and _last_page_by_code(application.form_fields))
    )


def _last_page_by_code(fields: _Fields | None) -> bool:
    """Whether a form is read page by page and code alone fills its last page."""
    if not fields or (last := _last_page(fields)) is None:
        return False
    on = _page_range(fields, last)
    return by_code_only(fields[on.start : on.stop])


def _moves_later_pages(fields: _Fields, posted: _Fields, page: int) -> bool:
    """Whether a page posted again would move a later page's indices, or stop before it."""
    old = _page_range(fields, page)
    return old.stop < len(fields) and (len(posted) != len(old) or not by_code_only(posted))


def _store_page(application: Application, posted: _Fields, page: int, data_dir: Path) -> bool:
    """Store a page's fields in place of its own and clear its errors; plan the page if code
    fills it alone, keeping the other pages' actions. Whether it waits for drafting.
    A profile that does not load is kept as the fill_error: the page is not served."""
    fields = application.form_fields or []
    old = _page_range(fields, page)
    last = _last_page(fields) or 0
    application.form_fields = [*fields[: old.start], *posted, *fields[old.stop :]]
    _clear_page_error(application, page)
    if page >= last:  # the fill served, and its fill_error, are the last page's
        application.fill_error = None
    application.fill_failed_at = None
    kept = [action for action in application.fill_plan or [] if action["field"] not in old]
    application.fill_plan = kept
    if not by_code_only(posted):
        return True
    try:
        actions, _ = by_code(posted, {}, load_profile(data_dir), cv=False)
    except ProfileError as error:  # its message holds no value of the profile
        application.fill_error = str(error)
        return False
    planned = [{**action.model_dump(), "field": action.field + old.start} for action in actions]
    application.fill_plan = sorted([*kept, *planned], key=lambda action: action["field"])
    return False


def _clear_page_error(application: Application, page: int) -> None:
    """Clear the form_url_error of a page read page by page, once that page is posted."""
    if application.form_failed_page in (None, page):
        application.form_url_error = application.form_failed_page = None


def _form_failed(application: Application, reason: str, now: datetime, page: int | None) -> None:
    """Record a form not read, asked for again after the next scan; after the last failure
    allowed, drop its URL so the candidate pastes one, unless not_read: the URL stays, and is
    asked no more. A sign-in page, a site outside the extension's list or a page with no field
    keeps its URL without counting; the last two stop asking. A later page of a form read page
    by page keeps its URL, its pages and its state: the error shows
    until that page is posted."""
    application.form_failed_at = now.astimezone(UTC).replace(tzinfo=None)  # as the scans' times
    if application.state != ApplicationState.CREATED:  # form_captured or answers_checked
        application.form_url_error, application.form_failed_page = f"form_{reason}", page
        return
    if reason in ("sign_in_needed", "not_allowed", "no_field"):
        application.form_url_error = f"form_{reason}"
        return
    application.form_url_error = None  # a sign-in page's: this failure is another
    application.form_failures += 1
    if application.form_failures >= MAX_FORM_FAILURES:
        if reason != "not_read":  # a form not read keeps its URL, for the agent (form_reader)
            application.form_url = None
        application.form_url_error = f"form_{reason}"


# The states of a form filled once, which the candidate may ask to fill again.
FILL_AGAIN_STATES = (ApplicationState.FILLED, ApplicationState.REVIEWED,
                     ApplicationState.FORM_CHECKED, ApplicationState.VALIDATED)  # fmt: skip


class FillToDo(BaseModel):
    application_id: int
    url: str
    page: int | None = None  # a form read page by page: its last page, its fields counted from 0
    actions: list[FillAction]  # none sends: ADR 0003
    labels: list[str]  # the fields captured there, in order: the add-another blocks it adds
    sections: list[str | None]  # their sections' names, as captured: where it adds them
    again: bool | None = None  # the candidate resumes a form filled once: its tab, else a new one


_Text = Annotated[str, Field(max_length=MAX_TEXT)]


class FieldFilled(BaseModel):
    """One field as the extension left it: its value, the file attached, or why not filled."""

    model_config = ConfigDict(extra="forbid")

    field: int = Field(ge=0)
    value: _Text | list[_Text] | None = None
    file: str | None = Field(None, max_length=MAX_LABEL)
    unfilled: str | None = Field(None, max_length=MAX_LABEL)


class FormFilled(BaseModel):
    fields: list[FieldFilled] = Field(max_length=MAX_FIELDS)
    screenshot: str | None = Field(None, max_length=MAX_SCREENSHOT)  # a PNG, in base64
    page: int | None = Field(None, ge=1, le=MAX_FIELDS)  # page by page: the page served
    final: bool = False  # that page shows a send button or is a review page: it is not turned


class FillFailed(BaseModel):
    reason: Literal[
        "not_allowed", "not_loaded", "not_filled", "not_turned", "sign_in_needed", "no_screenshot"
    ]


def _fill_waiting(application: Application, last_scan: datetime | None) -> bool:
    """With a plan and a form's URL: answers_checked, or form_captured with a last page code
    planned and no fill_error but a failure's, not failed since the last scan started and the
    last page not turned; or filled once and asked to fill again."""
    failed = application.fill_failed_at
    retry = failed is None or (last_scan is not None and last_scan > failed)
    if application.fill_again_at is not None:
        ready = application.state in FILL_AGAIN_STATES
    elif application.state == ApplicationState.FORM_CAPTURED:
        planned = application.fill_error is None or failed is not None  # a profile's error: not
        ready = planned and retry and _last_page_by_code(application.form_fields)
    else:
        ready = application.state == ApplicationState.ANSWERS_CHECKED and retry
    ready = ready and (application.fill_again_at is not None or not _turned(application))
    return (
        application.user_id == LOCAL_USER_ID
        and application.fill_plan is not None
        and application.form_url is not None
        and application.read_in_chrome_at is None  # the form_filler agent's (_fill_in_chrome)
        and ready
    )


def _waiting_fill(session: Session, application_id: int) -> Application:
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if not _fill_waiting(application, _last_scan(session)):
        raise HTTPException(409, f"Application {application_id} is not waiting to be filled.")
    return application


@router.get("/fills", response_model_exclude_none=True)  # a form read at once: no page
def fills(request: Request, later: BackgroundTasks) -> list[FillToDo]:
    """The applications waiting for the extension to fill their form; a form read in Chrome is
    filled there by the form_filler agent instead, started by this ask."""
    with Session(request.app.state.engine) as session:
        last_scan = _last_scan(session)
        checked = session.scalars(
            select(Application)
            .where(
                Application.state.in_(
                    [ApplicationState.ANSWERS_CHECKED, ApplicationState.FORM_CAPTURED]
                )
                | Application.fill_again_at.is_not(None)
            )
            .order_by(Application.id)
        )
        to_do = [
            _fill_to_do(
                a.id, a.form_url, a.fields_to_fill, a.fill_plan, a.fill_again_at is not None
            )
            for a in checked
            if a.form_url is not None and a.fill_plan is not None and _fill_waiting(a, last_scan)
        ]
        _fill_in_chrome(request, later, session)
        return to_do


def _fill_in_chrome(request: Request, later: BackgroundTasks, session: Session) -> None:
    """Start the form_filler agent in the background on the first form read in Chrome whose fill
    is planned and that no run holds, within the caps of applai.settings; one per ask, as one
    ask's tasks run one after the other. Not in the demo, nor without the watch or ApplAI's
    address. A cap ApplAI cannot use stops that application with its code (fill_error)."""
    from applai import form_filler  # imported here: it imports this module

    state = request.app.state
    if state.watch is None or state.address is None:
        return
    runner: AgentRunner = state.watch.runner
    read = session.scalars(
        select(Application)
        .where(Application.user_id == LOCAL_USER_ID, Application.read_in_chrome_at.is_not(None))
        .where(
            (Application.state == ApplicationState.ANSWERS_CHECKED)
            | Application.fill_again_at.is_not(None)
        )
        .order_by(Application.id)
    )
    for application_id in [a.id for a in read if fill_agent_waiting(a)]:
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
                later.add_task(form_filler.fill_in_chrome, state.engine, state.data_dir, runner,
                               application_id, state.address, lock, state.clock)  # fmt: skip
                started = True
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
    waiting = session.scalars(
        select(Application).where(
            Application.user_id == LOCAL_USER_ID, Application.read_in_chrome_at.is_not(None)
        )
    )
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


def _fill_to_do(
    application_id: int, url: str, fields: _Fields, plan: _Fields, again: bool
) -> FillToDo:
    """The fill of the whole form; of a form read page by page, its last page's alone."""
    actions, page, on = _actions(plan), _last_page(fields), range(len(fields))
    if page is not None:
        on = _page_range(fields, page)
        actions = [a.model_copy(update={"field": a.field - on.start})
                   for a in actions if a.field in on]  # fmt: skip
    captured = fields[on.start : on.stop]
    return FillToDo(application_id=application_id, url=url, page=page, actions=actions,
                    labels=[field["label"] for field in captured],
                    sections=[field.get("section") for field in captured],
                    again=True if again else None)  # fmt: skip


def _actions(plan: list[dict[str, Any]]) -> list[FillAction]:
    return [FillAction.model_validate(action) for action in plan]


@router.get("/fills/{application_id}/files/{slot}")
def fill_file(application_id: int, slot: Slot, request: Request) -> FileResponse:
    """The CV or the cover letter PDF a waiting application's plan attaches; else a 404."""
    data_dir: Path = request.app.state.data_dir
    with Session(request.app.state.engine) as session:
        plan = _waiting_fill(session, application_id).fill_plan or []
    if not any(a["kind"] == "attach" and a["value"] == slot for a in plan):
        raise HTTPException(404, f"The fill plan attaches no {slot}.")
    try:
        found = file_path(data_dir, application_id, slot)
    except ProfileError as error:  # its message holds no value of the profile
        raise HTTPException(500, str(error)) from None
    if found is None:
        raise HTTPException(404, f"No {slot} file.")
    path, name = found
    kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=kind, filename=name)


@router.post("/fills/{application_id}", status_code=204)
def fill_sent(
    application_id: int, body: FormFilled, request: Request, later: BackgroundTasks
) -> None:
    """Store the form as the extension filled it, and its screenshot; move it to filled,
    then review it in the background with the watch's runner (applai.review_form). A fill
    again replaces the fields and the screenshot, drops the old problems and any send
    authorization, moves a form checked or validated back to reviewed, and is reviewed again.
    Page by page, each page served is reported, its fields stored among the others'. A page
    turned keeps the state: its next page is read (forms). The final page before the answers
    gate is drafted, then served again once planned, and filled from there. A fill without
    its screenshot (the page of the filled fields) is refused with a 422: kept as the
    fill_error fill_no_screenshot, the state, the fields and the old image stay."""
    screenshot = _png(body.screenshot) if body.screenshot else None
    state = request.app.state
    with Session(state.engine) as session:
        application = _waiting_fill(session, application_id)
        again = application.fill_again_at is not None
        fields, filled = application.fields_to_fill, [f.model_dump() for f in body.fields]
        if body.page != _last_page(fields):
            raise HTTPException(409, f"Application {application_id} waits for another page.")
        if body.page is not None:  # the page's own fields, counted from the form's first
            on = _page_range(fields, body.page)
            kept = [f for f in application.filled_fields or [] if f["field"] not in on]
            ours = [{**f, "field": f["field"] + on.start} for f in filled if f["field"] < len(on)]
            filled = sorted([*kept, *ours], key=lambda f: f["field"])
        turned = body.page is not None and not body.final and not again
        drafting = application.state == ApplicationState.FORM_CAPTURED
        if screenshot is None and not turned and not drafting:  # the form shown is not checked
            _fill_failed(application, "no_screenshot", utc(state.clock()))
            session.commit()
            raise HTTPException(422, "A filled form needs the screenshot of its filled fields.")
        application.fill_error = None
        if turned:
            application.filled_fields = filled
            session.commit()
            return
        if drafting:
            application.fill_plan = None  # not served until planned after the answers gate
            session.commit()
            if state.watch is not None:
                later.add_task(draft_in_background, state.engine, state.data_dir,
                               state.watch.runner, application_id)  # fmt: skip
            return
        assert screenshot is not None
        application.filled_fields = filled
        try:
            form_filled(session, application)
        except TransitionError as error:  # another post moved it meanwhile
            raise HTTPException(409, str(error)) from None
        directory = state.data_dir / "applications" / str(application_id)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "filled.png").write_bytes(screenshot)
        session.commit()
    if state.watch is not None:
        later.add_task(
            review_in_background,
            state.engine,
            state.data_dir,
            state.watch.runner,
            application_id,
            state.clock,
        )


def form_filled(session: Session, application: Application) -> None:
    """Move an application whose form was just filled, in the caller's session: to filled; or,
    filled again, a form checked or validated back to reviewed, its ask ended and its old
    problems and send authorization dropped (ADR 0003). Raises TransitionError."""
    again = application.fill_again_at is not None
    application.fill_again_at = None
    if not again:
        move(session, application, ApplicationState.FILLED, Actor.FILLING)
        return
    if application.state in (ApplicationState.FORM_CHECKED, ApplicationState.VALIDATED):
        move(session, application, ApplicationState.REVIEWED, Actor.FILLING)
    application.review_problems = application.review_error = None
    application.send_authorized_at = None


def _png(screenshot: str) -> bytes:
    try:
        png = base64.b64decode(screenshot, validate=True)
    except ValueError:
        png = b""
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HTTPException(422, "The screenshot is not a PNG in base64.")
    return png


@router.post("/fills/{application_id}/failure", status_code=204)
def fill_failed(application_id: int, body: FillFailed, request: Request) -> None:
    """Record a form the extension could not fill; asked for again after the next scan, or,
    for a fill again, at the candidate's next ask."""
    with Session(request.app.state.engine) as session:
        application = _waiting_fill(session, application_id)
        _fill_failed(application, body.reason, utc(request.app.state.clock()))
        session.commit()


def _fill_failed(application: Application, reason: str, now: datetime) -> None:
    again = "again_" if application.fill_again_at is not None else ""
    application.fill_error = f"fill_{again}{reason}"
    application.fill_failed_at = now
    application.fill_again_at = None


@router.post("/fills/{application_id}/brought-forward", status_code=204)
def brought_forward(application_id: int, request: Request) -> None:
    """The form's tab was still open in the group: the extension made it active, and filled
    nothing, so the candidate's edits stay. It ends the ask to fill again; the state, the
    fields and the screenshot stay as they are."""
    with Session(request.app.state.engine) as session:
        application = _waiting_fill(session, application_id)
        if application.fill_again_at is None:
            raise HTTPException(409, f"Application {application_id} was not asked to be resumed.")
        application.fill_again_at = None
        application.fill_error = None
        session.commit()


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
        ):  # as the candidate's ask does (applai.app.fill_again)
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


@router.post("/sends/{application_id}", status_code=204)
def send_done(
    application_id: int, request: Request, later: BackgroundTasks, body: SendDone | None = None
) -> None:
    """Record a form submitted and confirmed by the extension, moving validated -> sent, with
    what the candidate changed in the tab before (validation.record_send_corrections), and
    write it back to Notion, as after every send (ADR 0006). Fields that cannot be kept are
    not read: the send is recorded all the same."""
    shown = None
    with suppress(ValidationError):
        if body is not None and body.fields is not None:
            shown = [field.model_dump() for field in _SHOWN.validate_python(body.fields)]
    state = request.app.state
    with Session(state.engine) as session, session.begin():
        application = _waiting_send(session, application_id)
        try:
            validation.mark_sent(session, LOCAL_USER_ID, application_id)
        except TransitionError as error:
            raise HTTPException(409, str(error)) from None
        validation.record_send_corrections(session, application, shown)
    later.add_task(notion.write_sent_in_background, state.engine, state.data_dir, application_id)


@router.post("/sends/{application_id}/failure", status_code=204)
def send_failed(application_id: int, body: SendFailed, request: Request) -> None:
    """Record a send failure and clear send_authorized_at so it is never retried blindly."""
    with Session(request.app.state.engine) as session, session.begin():
        app = _waiting_send(session, application_id)
        app.send_authorized_at = None
        app.send_error = f"send_{body.reason}"


# Final validation lifts the lock (ADR 0011): the send path is then the extension's (ADR 0003).
_LIFTED = (ApplicationState.VALIDATED, ApplicationState.SENT, ApplicationState.DROPPED)
LOCK_FAILED = "fill_lock_failed"


class LockedTab(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tab_id: int = Field(ge=0)  # Chrome's tab id


class Lock(BaseModel):
    application_id: int
    tab_id: int
    set: bool  # the extension reported it set


class LockStatus(BaseModel):
    status: Literal["pending", "set", "failed", "lifted"]
    tab_id: int | None


def _lifted(app: Application) -> bool:
    """Whether final validation lifted the application's lock; a validated form the agent is
    asked to fill again in Chrome is locked again, in its new tab (applai.form_filler)."""
    again = app.fill_again_at is not None and app.read_in_chrome_at is not None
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


@router.get("/locks")
def locks(request: Request) -> list[Lock]:
    """The filling agents' tabs the extension locks against sending, below final validation."""
    with Session(request.app.state.engine) as session:
        rows = session.scalars(
            select(Application)
            .where(Application.user_id == LOCAL_USER_ID, Application.lock_tab.is_not(None))
            .order_by(Application.id)
        )
        return [
            Lock(application_id=a.id, tab_id=a.lock_tab, set=a.lock_set_at is not None)
            for a in rows
            if a.lock_tab is not None and not _lifted(a)
        ]


@router.get("/locks/{application_id}")
def lock_status(application_id: int, request: Request) -> LockStatus:
    """For the filling agent's hook (applai.chrome_hook): whether its tab is locked yet, its lock
    failed (the agent stops), or final validation lifted it (the agent may act no more)."""
    with Session(request.app.state.engine) as session:
        app = session.get(Application, application_id)
        if app is None or app.user_id != LOCAL_USER_ID:
            raise HTTPException(404, "no such application")
        if _lifted(app):
            return LockStatus(status="lifted", tab_id=None)
        if app.fill_error == LOCK_FAILED:
            return LockStatus(status="failed", tab_id=None)
        status = "set" if app.lock_set_at is not None else "pending"
        return LockStatus(status=status, tab_id=app.lock_tab)


@router.post("/locks/{application_id}", status_code=204)
def lock_tab(application_id: int, body: LockedTab, request: Request) -> None:
    """The hook's report of the tab its agent opened: it replaces any earlier run's, not set yet,
    and clears an earlier lock's failure."""
    with Session(request.app.state.engine) as session, session.begin():
        app = _locked(session, application_id)
        app.lock_tab, app.lock_set_at = body.tab_id, None
        if app.fill_error == LOCK_FAILED:
            app.fill_error = None


@router.post("/locks/{application_id}/set", status_code=204)
def lock_set(application_id: int, body: LockedTab, request: Request) -> None:
    """The extension guards the tab, in its page and after each navigation."""
    with Session(request.app.state.engine) as session, session.begin():
        app = _locked(session, application_id, body.tab_id)
        app.lock_set_at = app.lock_set_at or utc(request.app.state.clock())


@router.post("/locks/{application_id}/failure", status_code=204)
def lock_failed(application_id: int, body: LockedTab, request: Request) -> None:
    """The extension could not lock the tab (gone, or its page not scriptable): the lock ends,
    the failure shows on the application and its agent is stopped (applai.chrome_hook); the
    state stays. Only the next agent's tab clears it (lock_tab)."""
    with Session(request.app.state.engine) as session, session.begin():
        app = _locked(session, application_id, body.tab_id)
        app.lock_tab = app.lock_set_at = None
        app.fill_error = LOCK_FAILED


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
