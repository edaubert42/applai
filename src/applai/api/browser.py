"""JobTeaser's, WTTJ's, Google's, Workday's, Workable's and HelloWork's pages, and the forms filled
and sent, through the applAI extension in the candidate's own Chrome (ADR 0005).

Those sites refuse applAI's requests, so the scan leaves their offers new (EXTENSION_SITES in
applai.watch.details); each minute the extension asks for them and sends back each page read
with the browser's session. Only its origin reaches the pages routes (SameOriginWrites in
applai.app); the routes hold only HTTP: which pages are listed (in_tab among them) and how each
page received is read are applai.offers.extension_pages's.

The offer page that gives an accepted offer's form URL is listed (GET /apply-links) and answered
here; its rules are applai.apply.apply_page's, the routes keep the HTTP.

Once that answer ends the form's URL step, with a URL or none, the form_reader agent reads the
form (applai.texts.form_reader, ADR 0013). The extension reads no form and clicks no « Postuler »:
a tab it kept at a sign-in page that no longer shows one is reported (signed_in), and the
failure it paused is cleared.
The apply page of an accepted offer (GET /apply-links) is checked for a closed offer as the
pages are (applai.offers.closed): a closed offer is not listed again, nor its link used.

Filling: the form_filler agent fills each form (applai.form.form_filler, ADR 0013); one code read,
only what code left (applai.apply.code_fill, ADR 0019). Its ask for the locks (GET /locks), each
minute and before each send, starts the agent once answered. form_filled (applai.form.fill_queue)
moves a form filled.
Fill again, « Reprendre la candidature »: the candidate's ask (POST /api/applications/{id}/
fill-again) clears its send authorization and ends fast apply (fill_again, applai.apply.fast_apply):
the candidate authorizes that send. The agent fills it again in a new tab; the form filled
again is reviewed again, its old problems dropped, and a form checked or validated moves back
to reviewed: the candidate checks it again first.

Send lock (ADR 0011): its rules are applai.chrome.send_lock's; the routes /locks take its reports.

Welcome to the Jungle's matches, the Google site: searches of offers posted only on an ATS and
Glassdoor's ratings are read while a scan runs (applai.pipeline.scan_reads).

Tabs: each minute the extension posts the URLs of the tabs of its "ApplAI" group, no other tab;
Applications shows whether each filled form's tab is open (applai.applications). Without a
post within CONNECTED_FOR the answer is unknown, not closed. An agent's tab is in no such group:
it shows open while its lock stands, closed once the extension reports the lock failed.
"""

import base64
import binascii
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated, Any

import httpx2
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from starlette.datastructures import State

from applai import models
from applai.api.form import _run_gate  # pyright: ignore[reportPrivateUsage]
from applai.apply import apply_page
from applai.chrome import send_lock
from applai.chrome.extension import (
    BROWSER_PREFIX,
    LockedTab,
    is_connected,
    keep_tabs,
    record_ask,
    record_extension_version,
)
from applai.form import validation
from applai.form.fill_queue import FORM_FILLER
from applai.models import LOCAL_USER_ID, Application
from applai.models.base import utc
from applai.offers import extension_pages
from applai.orchestrator import (
    FILL_AGAIN_STATES,
)
from applai.pipeline import scan_reads
from applai.pipeline.filling import fill_next
from applai.texts import form_reader
from applai.texts.capture import MAX_FIELDS
from applai.watch import ats_search, wttj
from applai.watch.page.logos import MAX_LOGO_BYTES
from applai.watch.scan import Watch

MAX_URL = 4096  # characters of a tab's URL
MAX_TABS = 500  # tabs posted at once

router = APIRouter(prefix=BROWSER_PREFIX, dependencies=[Depends(record_extension_version)])


class PageToRead(BaseModel):
    offer_id: int
    url: str
    in_tab: bool  # read in a tab whatever its https host: it answered applAI 403


class PageSent(BaseModel):
    html: str


class PageFailed(BaseModel):
    status: int | None = Field(None, ge=100, le=599)  # the page's; none: it was not fetched


class BrowserStatus(BaseModel):
    connected: bool  # the extension asked within CONNECTED_FOR
    last_asked_at: datetime | None


@router.get("/pages")
def pages(request: Request) -> list[PageToRead]:
    """The pages waiting for the extension; the time of this ask is kept for the status."""
    record_ask(request)
    return [PageToRead(**p._asdict()) for p in extension_pages.listed(request.app.state)]


@router.post("/pages/{offer_id}", status_code=204)
def page_sent(offer_id: int, body: PageSent, request: Request, later: BackgroundTasks) -> None:
    """Describe a waiting offer from its page's HTML; a page with no text is a failure."""
    try:
        task = extension_pages.received(request.app.state, offer_id, body.html)
    except extension_pages.Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None
    if task:
        later.add_task(task)


@router.post("/pages/{offer_id}/failure", status_code=204)
def page_failed(offer_id: int, body: PageFailed, request: Request, later: BackgroundTasks) -> None:
    """Record a page the extension could not read."""
    try:
        task = extension_pages.failed(request.app.state, offer_id, body.status)
    except extension_pages.Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None
    if task:
        later.add_task(task)


class MatchesToRead(BaseModel):
    url: str | None  # the first matches page, while the running scan waits for it


class MatchesSent(BaseModel):
    page: int = Field(ge=1, le=wttj.MAX_PAGES)  # in the extension's round, across the lists
    url: str = Field(pattern=rf"^{wttj.PAGE.pattern}$")  # pydantic's pattern is unanchored
    html: str


class MatchesRead(BaseModel):
    new_offers: int
    next_page: str | None  # none: the extension stops


@router.get("/wttj-matches")
def wttj_matches(request: Request) -> MatchesToRead:
    """Welcome to the Jungle's matches page (applai.watch.wttj), to read once per scan, running or
    ended: the extension asks once a minute, after a short scan has ended."""
    due = scan_reads.matches_due(request.app.state)
    return MatchesToRead(url=wttj.page_url(1) if due else None)


@router.post("/wttj-matches")
def wttj_matches_sent(body: MatchesSent, request: Request, later: BackgroundTasks) -> MatchesRead:
    """Make each card not known yet a new offer, screened, read and triaged in the background as
    the scan does; a page with no card records why on the last scan, and ends the round."""
    state = request.app.state
    watch: Watch | None = state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    added, next_page = scan_reads.receive_matches(state, body.html, body.page, body.url)
    later.add_task(scan_reads.take_matches, state, watch, added)
    return MatchesRead(new_offers=len(added), next_page=next_page)


@router.post("/wttj-matches/failure", status_code=204)
def wttj_matches_failed(request: Request) -> None:
    """The extension could not read the matches page: recorded on the last scan."""
    scan_reads.matches_answered(request.app.state, [wttj.NOT_READ])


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


@router.get("/glassdoor")
def glassdoor_asked(request: Request) -> GlassdoorToRead:
    """The company whose Glassdoor rating the extension reads next (applai.watch.glassdoor)."""
    company, url = scan_reads.next_company(request.app.state)
    return GlassdoorToRead(company=company, url=url)


@router.post("/glassdoor")
def glassdoor_sent(body: GlassdoorSent, request: Request) -> GlassdoorRead:
    """Keep the rating of a company's search page, or that the page was unreadable: recorded on
    the last scan, whose other companies then wait. Answers the next company to read, and the
    logo of the card that gave the rating when the company has none in logos/ yet."""
    state = request.app.state
    wanted = scan_reads.receive_rating(state, body.company, body.html)
    logo = GlassdoorLogo(company=body.company, url=wanted) if wanted else None
    company, url = scan_reads.next_company(state)
    return GlassdoorRead(company=company, url=url, logo=logo)


@router.post("/glassdoor/logo", status_code=204)
def glassdoor_logo(body: GlassdoorLogoSent, request: Request) -> None:
    """Keep the logo the extension fetched from Glassdoor for a company that has none; one
    already kept stays. An image that is not one, or too big, keeps nothing: 422."""
    try:
        content = base64.b64decode(body.data, validate=True)
    except binascii.Error:
        raise HTTPException(422, "not base64") from None
    if not scan_reads.receive_logo(request.app.state, body.company, body.type, content):
        raise HTTPException(422, "not a logo")


class AtsSearchToRead(BaseModel):
    query: str | None  # none: the extension reads nothing more
    url: str | None  # its Google search


class AtsSearchSent(BaseModel):
    query: str = Field(min_length=1, max_length=ats_search.MAX_CHARS)
    html: str | None = None  # none: the tab did not load


@router.get("/ats-search")
def ats_search_asked(request: Request) -> AtsSearchToRead:
    """The Google site: search the extension reads next (applai.watch.ats_search)."""
    query, url = scan_reads.next_search(request.app.state)
    return AtsSearchToRead(query=query, url=url)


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
    added = scan_reads.receive_search(state, body.query, body.html)
    later.add_task(scan_reads.take_matches, state, watch, added)
    query, url = scan_reads.next_search(state)
    return AtsSearchToRead(query=query, url=url)


class ApplyPageToRead(BaseModel):
    application_id: int
    url: str


@router.get("/apply-links")
def apply_pages(request: Request) -> list[ApplyPageToRead]:
    """The LinkedIn, JobTeaser and Welcome to the Jungle offer pages whose Postuler link the
    extension is to fetch, once each: an answer, even a failure, ends the wait."""
    with Session(request.app.state.engine) as session:
        return [ApplyPageToRead(application_id=i, url=u) for i, u in apply_page.waiting(session)]


@router.post("/apply-links/{application_id}", status_code=204)
def apply_page_sent(
    application_id: int, body: PageSent, request: Request, later: BackgroundTasks
) -> None:
    """Record the form's URL found in an offer page's HTML, or why there is none."""
    state = request.app.state
    try:
        ended = apply_page.received(
            state.engine, application_id, body.html, _http(state), utc(state.clock())
        )
    except apply_page.Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None
    if ended:
        _read_in_chrome(request, later, application_id)


@router.post("/apply-links/{application_id}/failure", status_code=204)
def apply_page_failed(
    application_id: int, body: PageFailed, request: Request, later: BackgroundTasks
) -> None:
    """Record an offer page the extension could not fetch; a Google Jobs search that failed
    finds the form as without it."""
    state = request.app.state
    try:
        apply_page.failed(state.engine, application_id, body.status, _http(state))
    except apply_page.Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None
    _read_in_chrome(request, later, application_id)


def _http(state: State) -> httpx2.Client | None:
    """The watch's HTTP client, none without the watch."""
    watch: Watch | None = state.watch
    return watch and watch.http


def _read_in_chrome(request: Request, later: BackgroundTasks, application_id: int) -> None:
    """Once a route ended the form's URL step, start the form_reader agent in the background;
    not in the demo, nor without the watch or applAI's address, nor on copilot (code_fill's)."""
    state = request.app.state
    with Session(state.engine) as session:
        a = session.get_one(Application, application_id)
    if state.watch is None or state.address is None or not form_reader.to_read(a) or a.copilot_at:
        return
    later.add_task(form_reader.read_in_chrome, state.engine, state.data_dir, state.watch.runner,
                   application_id, state.address, state.clock, state.draft)  # fmt: skip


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
            application.send_error = None
            models.stop(application, models.FILL_AGAIN)
        session.commit()


class SendFailed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: validation.SendReason


@router.get("/sends")
def sends(request: Request) -> list[validation.SendToDo]:
    """Validated applications with an active send authorization and form URL (ADR 0003)."""
    with Session(request.app.state.engine) as session:
        return validation.to_send(session, LOCAL_USER_ID)


class SendDone(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: Any = None  # read in the tab before the send (validation.FieldShown); none: not read


class FieldsRead(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: list[validation.FieldShown] = Field(max_length=MAX_FIELDS)


class CopilotSend(SendDone):
    read_error: bool = False


@router.post("/sends/{application_id}", status_code=204)
def send_done(
    application_id: int, request: Request, later: BackgroundTasks, body: SendDone | None = None
) -> None:
    """Record a form submitted and confirmed by the extension, moving validated -> sent, with
    what the candidate changed in the tab before (validation.record_send_corrections), and
    write it back to Notion, as after every send (ADR 0006). Fields that cannot be kept are
    not read: the send is recorded all the same."""
    fields = body.fields if body is not None else None
    state = request.app.state
    with Session(state.engine) as session:
        _run_gate(
            session,
            lambda: validation.record_extension_send(
                session, LOCAL_USER_ID, application_id, fields
            ),
        )
    later.add_task(
        validation.write_sent_in_background, state.engine, state.data_dir, application_id
    )


@router.post("/sends/{application_id}/failure", status_code=204)
def send_failed(application_id: int, body: SendFailed, request: Request) -> None:
    """Record a send failure and clear send_authorized_at so it is never retried blindly."""
    with Session(request.app.state.engine) as session:
        _run_gate(
            session,
            lambda: validation.record_send_failure(
                session, LOCAL_USER_ID, application_id, body.reason, utc(request.app.state.clock())
            ),
        )


_IN_TAB = (form_reader.AGENT, FORM_FILLER)  # the agents that work in a copilot tab


def _agents_working(request: Request) -> set[int]:
    """The applications form_reader or form_filler runs on (applai.chrome.send_lock)."""
    watch: Watch | None = request.app.state.watch
    running = watch.runner.running() if watch is not None else {}
    return {application_id for application_id, agent in running.items() if agent in _IN_TAB}


@contextmanager
def _refused() -> Generator[None]:
    """Answer a report the send lock refuses with its status and reason."""
    try:
        yield
    except send_lock.Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None


@router.get("/locks", response_model=list[send_lock.Lock], response_model_exclude_none=True)
def locks(request: Request, later: BackgroundTasks) -> list[send_lock.Lock]:
    """The filling agents' tabs the extension locks against sending, below final validation.
    This ask, each minute and before each send, then starts the form_filler agent: after the
    answer, which a start that fails never changes (applai.pipeline.filling)."""
    group_tabs: send_lock.GroupTabs = request.app.state.copilot_group_tabs
    working = _agents_working(request)
    with Session(request.app.state.engine) as session:
        listed = send_lock.locks(session, group_tabs, working, request.app.state.reader_tabs)
    later.add_task(fill_next, request.app.state)
    return listed


@router.get("/locks/{application_id}", response_model_exclude_unset=True)
def lock_status(application_id: int, request: Request) -> send_lock.LockStatus:
    """For the filling agent's hook (applai.chrome.hook): whether its tab is locked yet, its lock
    failed (the agent stops), or final validation lifted it (the agent may act no more). For
    the extension: once sent or dropped, the application ended, with the hosts its agents
    were held to (none when its URL is not a web page's); and for its side panel, whether an
    agent works in that tab now."""
    working = _agents_working(request)
    with _refused(), Session(request.app.state.engine) as session:
        state = request.app.state
        return send_lock.status(
            session, application_id, state.reader_tabs, state.copilot_group_tabs, working
        )


@router.post("/locks/{application_id}", status_code=204)
def lock_tab(application_id: int, body: LockedTab, request: Request) -> None:
    """The hook's report of the tab its agent works in: replaces any earlier run's (keeping
    lock_set_at when the same tab stays locked), and clears an earlier lock's failure."""
    with _refused(), Session(request.app.state.engine) as session, session.begin():
        send_lock.lock_tab(session, application_id, body.tab_id, request.app.state.reader_tabs)
    request.app.state.copilot_group_tabs.pop(application_id, None)


@router.post("/locks/{application_id}/group", status_code=204)
def lock_group(application_id: int, body: LockedTab, request: Request) -> None:
    """The hook's report of the blank tab in a copilot agent's group, so the extension can move
    the candidate's tab into it."""
    with _refused(), Session(request.app.state.engine) as session:
        send_lock.lock_group(session, application_id)
    request.app.state.copilot_group_tabs[application_id] = send_lock.GroupTab(body.tab_id)


@router.post("/locks/{application_id}/set", status_code=204)
def lock_set(application_id: int, body: send_lock.LockSet, request: Request) -> None:
    """The extension guards the tab, in its page and after each navigation."""
    now, readers = utc(request.app.state.clock()), request.app.state.reader_tabs
    working = _agents_working(request)
    with _refused(), Session(request.app.state.engine) as session, session.begin():
        if not send_lock.set_too_early(session, application_id, body, working):
            send_lock.lock_set(session, application_id, body.tab_id, now, readers)


@router.post("/locks/{application_id}/failure", status_code=204)
def lock_failed(application_id: int, body: send_lock.LockFailure, request: Request) -> None:
    """The extension could not lock the tab (gone, or its page not scriptable): the lock ends,
    the failure shows on the application and its agent is stopped (applai.chrome.hook); the
    state stays. Only the next agent's tab clears it (lock_tab). left_site: a copilot tab an
    agent works in left its hosts (409 otherwise); it ends the same, and the tab is kept."""
    working, readers = _agents_working(request), request.app.state.reader_tabs
    with _refused(), Session(request.app.state.engine) as session, session.begin():
        send_lock.lock_failed(session, application_id, body, working, readers)
    request.app.state.copilot_group_tabs.pop(application_id, None)


class TabsOpen(BaseModel):
    urls: list[Annotated[str, Field(max_length=MAX_URL)]] = Field(max_length=MAX_TABS)


@router.post("/tabs", status_code=204)
def tabs_open(body: TabsOpen, request: Request) -> None:
    """Keep the URLs of the tabs of the extension's group, and when they were posted. A post
    refused keeps the previous ones, which expire CONNECTED_FOR after their own post."""
    keep_tabs(request, body.urls)


@router.get("/status")
def status(request: Request) -> BrowserStatus:
    """Whether the extension asked for pages lately, for Réglages."""
    asked: datetime | None = request.app.state.extension_asked_at
    if asked is None:
        return BrowserStatus(connected=False, last_asked_at=None)
    return BrowserStatus(connected=is_connected(request), last_asked_at=asked.astimezone(UTC))
