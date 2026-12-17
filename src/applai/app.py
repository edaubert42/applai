"""applAI's web app: the API under /api, and the built frontend at / when there is one.

The app opens the candidate's database when it starts, and closes it when it stops; given
a watch, it also runs the scan's schedule meanwhile.
There is no authentication: applai serve listens on 127.0.0.1 only, for one local
candidate, whose rows carry LOCAL_USER_ID. A web page the candidate visits can still reach
it, so the app answers only requests for its own host, and writes only from its own origin.
"""

import mimetypes
import re
from collections.abc import AsyncGenerator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, nullcontext
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from urllib.parse import urlsplit

from alembic.runtime.migration import MigrationContext
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.datastructures import Headers
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import CursorResult, and_, not_, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Receive, Scope, Send

from applai import trace
from applai.agents import AgentError, AlreadyRunning
from applai.applications import Board, Row, board
from applai.apply import by_hand, by_hand_check, copilot, fast_apply
from applai.bench.triage import BenchError, BenchResults, bench_results
from applai.control import supervisor
from applai.control.control import Control, level_rates
from applai.control.services import ServicesStatus, services_status
from applai.costs import Costs, costs
from applai.database import hold_write_lock, open_database
from applai.demo import demo_fill
from applai.form import browser, choice_answers, review_form, street_answers, validation
from applai.form.browser import FORM_FILLER
from applai.form.filling import (
    CV,
    LETTER_PREFIX,
    Slot,
    file_path,
    letter_language,
    plan_in_background,
)
from applai.form.sent import SentError, sent_file
from applai.models import (
    LOCAL_USER_ID,
    Application,
    DraftAnswer,
    Offer,
    OfferOrigin,
    OfferState,
    Triage,
)
from applai.offers import offer_reader, reread
from applai.offers.quota import QuotaError, QuotaFull, check_accept, load_limits, quotas
from applai.offers.reread import RereadRefused
from applai.offers.review import Card, Decision, DecisionRequest, OfferNotFound, View, cards, decide
from applai.offers.screening import rescreen_waiting
from applai.orchestrator import SENT_STATES, Actor, ApplicationState, TransitionError, move
from applai.profile import Profile, ProfileError, load_profile
from applai.settings import SettingsError, extension_id, review_min_score
from applai.texts import correct, form_reader
from applai.texts.capture import find_form, landed
from applai.texts.cv import CvError, Lang, cv_name
from applai.texts.cv_generate import Contract, TitleRefused, generate_cv
from applai.texts.drafting import AGENT as DRAFTING
from applai.texts.drafting import (
    COVER_LETTER,
    DraftingError,
    draft_in_background,
    redraft_answer,
    redraft_short_letter,
)
from applai.watch import glassdoor, notion, refusal_notice
from applai.watch.details import IMAGE_TYPES, LOGOS_DIR, cached_logo
from applai.watch.scan import Clock, Scanner, ScanRefused, ScanStatus, Watch, local_now, run_scan

# Where the frontend's build lands in a checkout of this repository.
FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend" / "dist"


class Health(BaseModel):
    status: Literal["ok"]
    database_revision: str | None
    demo: bool  # the public demo (applai.demo.demo): nothing is sent


class OfferSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    url: str
    title: str
    company: str
    state: OfferState


class LabelRecorded(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    offer_id: int
    level: str
    decision: str
    reasons: list[str]
    note: str | None
    correction: bool


def _session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine) as session:
        yield session


_Session = Annotated[Session, Depends(_session)]

api = APIRouter(prefix="/api")


@api.get("/health")
def health(session: _Session, request: Request) -> Health:
    revision = MigrationContext.configure(session.connection()).get_current_revision()
    return Health(status="ok", database_revision=revision, demo=request.app.state.demo)


@api.get("/offers")
def offers(state: OfferState, session: _Session) -> list[OfferSummary]:
    """The candidate's offers in this state, newest first."""
    rows = session.scalars(
        select(Offer)
        .where(Offer.user_id == LOCAL_USER_ID, Offer.state == state)
        .order_by(Offer.created_at.desc(), Offer.id.desc())
    )
    return [OfferSummary.model_validate(row) for row in rows]


class NewOffer(BaseModel):
    """The URL of an offer the candidate adds by hand: https only, kept as given."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(max_length=2000)

    @field_validator("url")
    @classmethod
    def _https(cls, url: str) -> str:
        parts = urlsplit(url.strip())
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("the offer's URL starts with https://")
        return url.strip()


class OfferAdded(BaseModel):
    id: int
    url: str
    state: OfferState
    added: bool  # false: the URL was already known, and id is that offer's


@api.post("/offers", status_code=201)
def add_offer(body: NewOffer, session: _Session, response: Response) -> OfferAdded:
    """Add an offer the candidate found elsewhere, new and with origin manual: the next scan
    reads its page (the extension, for its hosts) and triages it. A URL already known (a LinkedIn
    offer in either form) is not added twice: 200, and the answer names the offer it belongs to."""
    offer = notion.offer_at(session, LOCAL_USER_ID, body.url)
    added = offer is None
    if offer is None:
        # The page gives the company; until it is read, the URL is the title.
        offer = Offer(user_id=LOCAL_USER_ID, url=body.url, title=body.url, company="")
        offer.origin = OfferOrigin.MANUAL
        session.add(offer)
        try:
            session.flush()
            # SQLite lets one writer through: the same offer in another form, added at the same
            # time, is seen here.
            rival = notion.offer_at(session, LOCAL_USER_ID, body.url, other_than=offer.id)
        except IntegrityError:  # the same URL added at the same time
            session.rollback()
            rival = notion.offer_at(session, LOCAL_USER_ID, body.url)
        if rival is None:
            session.commit()
        else:
            session.rollback()
            offer, added = session.get_one(Offer, rival.id), False
    if not added:
        response.status_code = 200
    return OfferAdded(id=offer.id, url=offer.url, state=OfferState(offer.state), added=added)


class ByHandRequest(NewOffer):
    """An offer's URL, with its title, company and text when its page cannot be read."""

    title: str | None = Field(None, min_length=1, max_length=300)
    company: str | None = Field(None, min_length=1, max_length=200)
    text: str | None = Field(None, min_length=1, max_length=100_000)

    @model_validator(mode="after")
    def _all_or_none(self) -> "ByHandRequest":
        if len({self.title is None, self.company is None, self.text is None}) > 1:
            raise ValueError("title, company and text go together")
        return self


@api.post("/by-hand", status_code=201)
def add_by_hand(body: ByHandRequest, session: _Session, request: Request) -> by_hand.Added:
    """Add a by-hand application (apply.by_hand): its offer read at once and accepted, no agent
    run on it. 422 in French when the page cannot be read: the candidate pastes its text; 409
    when the offer already has an application, naming it."""
    s = request.app.state
    watch: Watch | None = s.watch
    pasted = (body.title or "", body.company or "", body.text) if body.text else None
    try:
        added = by_hand.add(session, LOCAL_USER_ID, body.url, pasted, s.data_dir,
                            watch and watch.http, browser.utc(s.clock()))  # fmt: skip
        session.commit()
    except by_hand.Unreadable:
        raise HTTPException(422, by_hand.UNREADABLE) from None
    except by_hand.Taken as taken:
        raise HTTPException(409, taken.detail) from None
    except TransitionError as error:  # another click or decision meanwhile
        raise HTTPException(409, str(error)) from None
    except IntegrityError:  # the same URL added by another click meanwhile
        raise HTTPException(409, "L'offre a été ajoutée entre-temps : réessaie.") from None
    return added


@api.get("/applications")
def applications(session: _Session, request: Request) -> Board:
    """The candidate's applications: in progress, waiting, sent, refused, dropped, archived."""
    watch: Watch | None = request.app.state.watch
    running = watch.runner.running() if watch else {}
    blocked = supervisor.blocked(session, LOCAL_USER_ID)
    waits = browser.fill_waits(session, request.app.state.data_dir, running)
    statuses = notion.applied_statuses(request.app.state.data_dir)
    tabs = browser.open_tabs(request)
    found = board(session, LOCAL_USER_ID, tabs, running, blocked, waits, statuses)
    rows = [*found.in_progress, *found.waiting, *found.sent, *found.refused, *found.dropped]
    rows += found.archived
    rated = glassdoor.ratings(session, LOCAL_USER_ID, [row.company for row in rows])
    for row in rows:
        row.glassdoor = rated.get(row.company)
    _company_logos(request, rows)
    return found


@api.get("/applications/{application_id}/trace")
def application_trace(application_id: int, request: Request) -> trace.ApplicationTrace:
    """The timeline of an application: its agent runs and the candidate's gates, in order."""
    try:
        return trace.application_trace(request.app.state.engine, LOCAL_USER_ID, application_id)
    except trace.NotFound:
        raise HTTPException(404, "no such application") from None


def _min_score(request: Request) -> int:
    try:
        return review_min_score(request.app.state.data_dir)
    except SettingsError as error:
        raise HTTPException(status_code=500, detail=str(error)) from None


_MinScore = Annotated[int, Depends(_min_score)]


@api.get("/review")
def review(view: View, session: _Session, min_score: _MinScore, request: Request) -> list[Card]:
    """The cards of one view of the To review screen; a re-read ask nobody answered ends first."""
    reread.expire(session, browser.utc(request.app.state.clock()))
    session.commit()
    s = request.app.state
    statuses = notion.applied_statuses(s.data_dir)
    try:
        limits = load_limits(s.data_dir)
    except QuotaError as error:
        raise HTTPException(status_code=500, detail=str(error)) from None
    found = cards(session, LOCAL_USER_ID, view, min_score, statuses)
    places = quotas(
        session, LOCAL_USER_ID, limits, statuses, browser.utc(s.clock()), [c.company for c in found]
    )
    rated = glassdoor.ratings(session, LOCAL_USER_ID, [c.company for c in found])
    for card in found:
        card.quota = places.get(card.company)
        card.glassdoor = rated.get(card.company)
    _company_logos(request, found)
    return found


def _company_logos(request: Request, items: Sequence[Card | Row]) -> None:
    """An offer with no logo of its own shows the one kept for its company, as Notion does."""
    logos = request.app.state.data_dir / LOGOS_DIR
    for item in items:
        item.logo = item.logo or cached_logo(item.company, logos)


@api.post("/offers/{offer_id}/decision", status_code=201)
def decision(
    offer_id: int,
    body: DecisionRequest,
    session: _Session,
    min_score: _MinScore,
    request: Request,
    later: BackgroundTasks,
) -> LabelRecorded:
    """Record the candidate's decision on an offer as a label, and move the offer.

    An accepted offer's application then gets its form's URL in the background, with the
    watch's HTTP client (texts.capture), then the form_reader agent reads its form, unless the
    URL waits for the extension (texts.form_reader); without the watch, the candidate pastes it.
    A decline as already_applied also records its application sent outside applAI, in the same
    transaction, and writes back to Notion: nothing is looked for or sent (ADR 0003).
    fast_apply accepts the offer and records fast apply on its new application (ADR 0012).
    """
    sends = body.already_applied or body.decision == Decision.FAST_APPLY
    if sends and request.app.state.demo:  # a send recorded, or authorized in advance
        raise HTTPException(403, "Refused: nothing is sent in the demo.")
    s = request.app.state
    try:
        with session.begin():
            if body.accepts:
                check_accept(
                    session, LOCAL_USER_ID, offer_id, s.data_dir,
                    notion.applied_statuses(s.data_dir), browser.utc(s.clock()),
                )  # fmt: skip
            label = decide(session, LOCAL_USER_ID, offer_id, body, min_score)
            recorded = LabelRecorded.model_validate(label)
            application = session.scalar(
                select(Application).where(Application.offer_id == offer_id)
            )
            application_id = application.id if application else None
            if body.already_applied and application_id is not None:
                validation.mark_sent_outside(session, LOCAL_USER_ID, application_id)
            if body.decision == Decision.FAST_APPLY and application is not None:
                application.fast_apply_at = browser.utc(s.clock())
    except OfferNotFound:
        raise HTTPException(status_code=404, detail="no such offer") from None
    except QuotaFull as full:
        raise HTTPException(status_code=409, detail=full.quota.model_dump(mode="json")) from None
    except QuotaError as error:
        raise HTTPException(status_code=500, detail=str(error)) from None
    except TransitionError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    if body.already_applied and application_id is not None:
        later.add_task(notion.write_sent_in_background, s.engine, s.data_dir, application_id)
    watch: Watch | None = request.app.state.watch
    if body.accepts and application_id and watch:
        later.add_task(find_form, s.engine, application_id, watch.http)
        if s.address is not None:  # once found, or not, the form_reader reads it (ADR 0013)
            later.add_task(form_reader.read_in_chrome, s.engine, s.data_dir, watch.runner,
                           application_id, s.address, s.clock)  # fmt: skip
    return recorded


@api.post("/offers/{offer_id}/reread", status_code=202)
def reread_offer(offer_id: int, session: _Session, min_score: _MinScore, request: Request) -> None:
    """Ask the extension for the page of an offer described from its alert only, once more.

    409 when the offer cannot be read again, one is pending, or the extension is not connected
    (applai.offers.reread); the extension answers within a minute or so, the card shows the result.
    """
    offer = session.scalar(
        select(Offer).where(Offer.id == offer_id, Offer.user_id == LOCAL_USER_ID)
    )
    if offer is None:
        raise HTTPException(404, "no such offer")
    triage = session.scalar(select(Triage).where(Triage.offer_id == offer_id))
    try:
        reread.request(offer, triage, min_score, browser.utc(request.app.state.clock()))
    except RereadRefused as error:
        raise HTTPException(409, str(error)) from None
    if not browser.is_connected(request):
        session.rollback()
        raise HTTPException(409, "The applAI extension is not connected: open Chrome.")
    session.commit()


class FormUrl(BaseModel):
    """A form's URL the candidate pastes: http or https only."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(max_length=2000)

    @field_validator("url")
    @classmethod
    def _http(cls, url: str) -> str:
        parts = urlsplit(url.strip())
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("the form's URL starts with http:// or https://")
        return url.strip()


class FormUrlRecorded(BaseModel):
    form_url: str
    form_url_error: None = None


def _for_agents(session: Session, application_id: int) -> Application:
    """The candidate's application an agent is to run on: 404, and 409 when it is by hand."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if application.by_hand_at is not None:
        raise HTTPException(409, by_hand.BY_HAND)
    return application


@api.put("/applications/{application_id}/form-url")
def paste_form_url(
    application_id: int, body: FormUrl, session: _Session, request: Request, later: BackgroundTasks
) -> FormUrlRecorded:
    """Record the form's URL the candidate pasted on an application still created, the failures
    of the form before forgotten; the form_reader agent reads it at once, in the background
    (texts.form_reader). Refused while the agent reads the application's form, and by hand."""
    application = _for_agents(session, application_id)
    if application.state != ApplicationState.CREATED:
        raise HTTPException(409, f"Application {application_id} is past form capture.")
    s = request.app.state
    watch: Watch | None = s.watch
    url = landed(body.url, watch and watch.http)  # the site it lands on is the form's
    application.form_url, application.form_url_error = url, None
    application.form_failures, application.form_failed_at = 0, None
    application.form_agent_error = application.form_agent_reason = None
    if watch is None or s.address is None:  # as in the demo: nothing reads it
        session.commit()
    else:
        _start_reader(application_id, session, request, later, in_kept_tab=False)
    return FormUrlRecorded(form_url=url)


@api.post("/applications/{application_id}/retry-capture", status_code=202)
def retry_capture(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Run the form_reader agent again, in the background, on an application it failed to read
    (applai.texts.form_reader), with a fresh hook state: it opens a new tab and reads again. Nothing
    is filled, and only this route, capture_in_kept_tab and a paste run the agent again.

    Refused while the agent runs on it: its lock is taken here and released by the background
    task, however it ends."""
    _read_form_again(application_id, session, request, later, in_kept_tab=False)


@api.post("/applications/{application_id}/resume-capture", status_code=202)
def capture_in_kept_tab(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Run the form_reader agent again, in the background, on an application it stopped at a
    sign-in page or a captcha, once the candidate is through: with the hook state that stop
    kept, in its tab, or afresh when that tab is gone (applai.texts.form_reader). Refused while the
    agent runs on it, as retry_capture."""
    _read_form_again(application_id, session, request, later, in_kept_tab=True)


def _read_form_again(
    application_id: int,
    session: Session,
    request: Request,
    later: BackgroundTasks,
    in_kept_tab: bool,
) -> None:
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    error = application.form_agent_error
    if error is None or not form_reader.to_read(application):
        raise HTTPException(409, f"Application {application_id} has no failed form reading.")
    if copilot.tab_closed(application):
        raise HTTPException(409, copilot.TAB_CLOSED)
    if in_kept_tab and error not in form_reader.KEPT_ERRORS:
        raise HTTPException(409, f"Application {application_id} has no sign-in or captcha stop.")
    s = request.app.state
    if s.watch is None or s.address is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    application.form_agent_error = application.form_agent_reason = None
    _start_reader(application_id, session, request, later, in_kept_tab)


def _start_reader(
    application_id: int,
    session: Session,
    request: Request,
    later: BackgroundTasks,
    in_kept_tab: bool,
) -> None:
    """Commit the session with the form_reader's lock on the application held, then run it in
    the background, which releases the lock; 409 and nothing committed while it runs."""
    s = request.app.state
    try:
        lock = s.watch.runner.lock(form_reader.AGENT, application_id=application_id)
    except AlreadyRunning:
        raise HTTPException(
            409, f"The form of application {application_id} is being read."
        ) from None
    try:
        session.commit()
    except BaseException:  # the commit failed: no background task will release the lock
        lock.release()
        raise
    later.add_task(form_reader.read_in_chrome, s.engine, s.data_dir, s.watch.runner,
                   application_id, s.address, s.clock, lock, in_kept_tab)  # fmt: skip


@api.post("/applications/{application_id}/draft", status_code=202)
def draft(application_id: int, session: _Session, request: Request, later: BackgroundTasks) -> None:
    """Draft a form_captured application again, after a failure, in the background.

    Refused while Drafting runs on it: its lock is taken here and released by the
    background task, however it ends."""
    application = _for_agents(session, application_id)
    if application.state != ApplicationState.FORM_CAPTURED:
        raise HTTPException(409, f"Application {application_id} is not waiting for Drafting.")
    if request.app.state.watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    _start_drafting(application, session, request, later)


def _start_drafting(
    application: Application, session: Session, request: Request, later: BackgroundTasks
) -> None:
    """Commit the session with Drafting's lock on the application held and its last error
    forgotten, then draft it in the background, which releases the lock; 409 and nothing
    committed while it runs."""
    s, application_id = request.app.state, application.id
    try:
        lock = s.watch.runner.lock(DRAFTING, application_id=application_id)
    except AlreadyRunning:
        raise HTTPException(409, f"Application {application_id} is being drafted.") from None
    try:
        application.draft_error = None
        # a fill or page error left on the row (a form read page by page, taken back to this
        # state) is no stage of its own: Réessayer drafts, and the failure it shows is the new one
        application.fill_error = application.fill_failed_at = None
        application.form_url_error = application.form_failed_page = None
        session.commit()
    except BaseException:  # the commit failed: no background task will release the lock
        lock.release()
        raise
    later.add_task(draft_in_background, s.engine, s.data_dir, s.watch.runner, application_id, lock)


@api.post("/browser/copilot", status_code=202)
def copilot_start(
    body: copilot.CopilotRequest,
    session: _Session,
    min_score: _MinScore,
    request: Request,
    later: BackgroundTasks,
) -> copilot.Started:
    """Copilot's start (ADR 0014): the extension's click on the offer the candidate has open
    accepts it, or takes over its application in progress (applai.apply.copilot), one click at a
    time: the next one reads what this one committed."""
    with copilot.CLICKS:
        return _copilot_start(body, session, min_score, request, later)


def _copilot_start(body: copilot.CopilotRequest, session: Session, min_score: int,
                   request: Request, later: BackgroundTasks) -> copilot.Started:  # fmt: skip
    """The click's start, under copilot.CLICKS.

    A new application's form is captured as after a decision: its form's URL is looked for,
    then the form_reader agent reads it in the candidate's tab. One taken over below filled whose
    form_reader or Drafting failed is read or drafted again, as the retry routes do: 409 while
    that agent runs on it. Refused in the demo, and to any page but the extension's.
    """
    s = request.app.state
    if s.demo:
        raise HTTPException(403, "Refused: copilot fills nothing in the demo.")
    watch: Watch | None = s.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    statuses, now = notion.applied_statuses(s.data_dir), browser.utc(s.clock())
    try:
        application, created = copilot.start(
            session, LOCAL_USER_ID, body, s.data_dir, watch.http, statuses, now, min_score
        )
    except copilot.Duplicate as duplicate:
        raise HTTPException(409, duplicate.detail) from None
    except copilot.Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None
    except QuotaFull as full:
        raise HTTPException(409, full.quota.model_dump(mode="json")) from None
    except QuotaError as error:
        raise HTTPException(500, str(error)) from None
    except TransitionError as error:  # another click or decision meanwhile
        raise HTTPException(409, str(error)) from None
    except IntegrityError:  # the same URL created by another click meanwhile: its values unsaid
        raise HTTPException(409, "The offer was added meanwhile: click again.") from None
    started = copilot.Started(offer_id=application.offer_id, application_id=application.id)
    replan = False
    if application.form_agent_error is not None and form_reader.to_read(application):
        if s.address is not None:  # as a retry: a fresh hook state, in the candidate's tab
            application.form_agent_error = application.form_agent_reason = None
            if application.fill_error in (browser.LOCK_FAILED, browser.TAB_LEFT):
                application.fill_error = application.fill_failed_at = None
            _start_reader(started.application_id, session, request, later, in_kept_tab=False)
    elif application.state == ApplicationState.FORM_CAPTURED and application.draft_error:
        _start_drafting(application, session, request, later)
    elif application.state == ApplicationState.ANSWERS_CHECKED and application.fill_error:
        try:
            with watch.runner.lock(FORM_FILLER, application_id=application.id):
                application.fill_error = application.fill_failed_at = None
                application.fill_plan = application.fill_fields = None
                application.copilot_by_hand_at = application.copilot_send_unconfirmed_at = None
                application.copilot_send_note = None
                session.commit()
        except AlreadyRunning:
            raise HTTPException(409, f"Application {application.id} is being filled.") from None
        replan = True
    passed = application.state == ApplicationState.DRAFTED and copilot.pass_answers_gate(
        session, application
    )  # taken over at its answers gate: the click passes it
    session.commit()
    if passed or replan:
        later.add_task(s.plan_fill, s.engine, s.data_dir, watch.runner, started.application_id,
                       s.clock)  # fmt: skip
    if created:
        later.add_task(find_form, s.engine, started.application_id, watch.http)
        if s.address is not None:  # once found, or not, the form_reader reads it (ADR 0013)
            later.add_task(form_reader.read_in_chrome, s.engine, s.data_dir, watch.runner,
                           started.application_id, s.address, s.clock)  # fmt: skip
    return started


@api.post("/browser/copilot/preview")
def copilot_preview(
    body: copilot.PageRequest, session: _Session, request: Request
) -> copilot.Preview:
    """What the extension's click on the page would do, before it: the offer and application it
    takes, the page's language, the CV's languages and the refusal it would answer. Creates
    nothing."""
    s = request.app.state
    statuses, now = notion.applied_statuses(s.data_dir), browser.utc(s.clock())
    try:
        return copilot.preview(session, LOCAL_USER_ID, body, s.data_dir, statuses, now)
    except (ProfileError, QuotaError) as error:  # their messages quote no value
        raise HTTPException(500, str(error)) from None


class OfferRead(BaseModel):
    title: str
    company: str


@api.post("/browser/copilot/read-offer")
def copilot_read_offer(body: copilot.PageRequest, request: Request) -> OfferRead:
    """« Scanner l'offre »: the title and company the Offer reader reads in a page with no
    JSON-LD (applai.offers.offer_reader), for the preview and the click to use; 404 when it finds no
    offer, 502 when its run fails. Creates and records nothing; refused in the demo."""
    s = request.app.state
    if s.demo:
        raise HTTPException(403, "Refused: copilot reads nothing in the demo.")
    watch: Watch | None = s.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    try:
        found = offer_reader.read_offer(watch.runner, body.html)
    except AgentError as error:  # its message holds no page data
        raise HTTPException(502, str(error)) from None
    if found is None:
        raise HTTPException(404, offer_reader.NO_OFFER)
    return OfferRead(title=found[0], company=found[1])


@api.get("/browser/copilot")
def copilot_status(
    url: str, session: _Session, request: Request,
    company: str | None = None, title: str | None = None,
) -> copilot.Status:  # fmt: skip
    """Where the application of the offer at url, else of this company and title, stands, and
    the files its fill plan attaches, each with the URL that serves it; 404 when the offer has
    no application."""
    data_dir = request.app.state.data_dir
    try:
        return copilot.status(session, LOCAL_USER_ID, url, data_dir, company, title)
    except copilot.Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None
    except ProfileError as error:
        raise HTTPException(500, str(error)) from None


def _run_copilot[T](session: Session, fn: Callable[..., T], *args: Any, **kw: Any) -> T:
    try:
        with session.begin():
            return fn(session, LOCAL_USER_ID, *args, **kw)
    except copilot.Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None
    except TransitionError as error:
        raise HTTPException(409, str(error)) from None


@api.post("/browser/copilot/{application_id}/fields", status_code=204)
def copilot_fields(application_id: int, body: browser.FieldsRead, session: _Session) -> None:
    """Store one page's fields read before « Suivant » or send on a copilot application."""
    shown = [f.model_dump() for f in body.fields]
    _run_copilot(session, copilot.save_fields, application_id, shown)


@api.post("/browser/copilot/{application_id}/saved", status_code=204)
def copilot_saved(application_id: int, body: browser.FieldsRead, session: _Session) -> None:
    """Keep the values the extension read in the candidate's tab, for « Réessayer »."""
    shown = [f.model_dump() for f in body.fields]
    _run_copilot(session, copilot.save_edits, application_id, shown)


@api.post("/browser/copilot/{application_id}/sent", status_code=204)
@api.post("/browser/copilot/{application_id}/sent-by-hand", status_code=204)
def copilot_sent(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks,
    body: browser.CopilotSend | None = None,
) -> None:  # fmt: skip
    """Record a copilot send (confirmed or « Je l'ai envoyée »), corrections and Notion."""
    read_error = body.read_error if body is not None else False
    fields = None if body is None or read_error else browser.parse_shown(body.fields)
    if _run_copilot(session, copilot.record_sent, application_id, fields, read_error=read_error):
        s = request.app.state
        later.add_task(notion.write_sent_in_background, s.engine, s.data_dir, application_id)


@api.post("/browser/copilot/{application_id}/unconfirmed", status_code=204)
def copilot_unconfirmed(
    application_id: int, session: _Session, request: Request,
    body: browser.CopilotSend | None = None,
) -> None:  # fmt: skip
    """Record an unconfirmed send click on a copilot application; keeps state."""
    read_error = body.read_error if body is not None else False
    fields = None if body is None or read_error else browser.parse_shown(body.fields)
    now = browser.utc(request.app.state.clock())
    _run_copilot(
        session, copilot.mark_unconfirmed, application_id, now, fields, read_error=read_error
    )


@api.post("/browser/copilot/{application_id}/by-hand", status_code=204)
def copilot_by_hand(application_id: int, session: _Session, request: Request) -> None:
    """Record « Je finis à la main » after a fill failure, when no form_filler run is active."""
    watch: Watch | None = request.app.state.watch
    now = browser.utc(request.app.state.clock())
    try:
        runner = watch.runner if watch is not None else None
        lock = runner.lock(FORM_FILLER, application_id=application_id) if runner else nullcontext()
    except AlreadyRunning:
        raise HTTPException(409, f"Application {application_id} is being filled.") from None
    with lock:
        _run_copilot(session, copilot.finish_by_hand, application_id, now)


def _profile(request: Request) -> Profile:
    try:
        return load_profile(request.app.state.data_dir)
    except ProfileError as error:  # its message holds no value of the profile
        raise HTTPException(500, str(error)) from None


_Profile = Annotated[Profile, Depends(_profile)]


@api.get("/applications/{application_id}/draft")
def read_draft(application_id: int, session: _Session, profile: _Profile) -> correct.Draft:
    """The answers drafted for an application, each with the facts its sentences cite."""
    try:
        return correct.draft(session, LOCAL_USER_ID, application_id, profile)
    except correct.NotFound:
        raise HTTPException(404, "no such application") from None


@api.post("/applications/{application_id}/draft/{answer_id}")
def decide_answer(
    application_id: int,
    answer_id: int,
    body: correct.AnswerRequest,
    session: _Session,
    profile: _Profile,
    request: Request,
) -> correct.Answer:
    """Accept, edit or reject an answer, recorded as a label (applai.texts.correct).

    A rejected answer is then drafted again with the reason, while the candidate waits; if
    that fails (502) it stays rejected, and the candidate rejects or edits it again.
    """
    rejects = body.decision == correct.AnswerDecision.REJECT
    watch: Watch | None = request.app.state.watch
    if rejects and watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    try:
        with session.begin():
            answer = correct.decide(session, LOCAL_USER_ID, application_id, answer_id, body)
            decided = correct.answer_view(answer, profile)
    except correct.NotFound:
        raise HTTPException(404, "no such answer") from None
    except correct.GateRefused as error:
        raise HTTPException(409, str(error)) from None
    if not rejects or watch is None:
        return decided
    try:
        answer = redraft_answer(
            watch.runner, request.app.state.engine, answer_id, body.reason or "", profile
        )
    except (AgentError, DraftingError) as error:  # these messages hold no candidate data
        raise HTTPException(502, str(error)) from None
    return correct.answer_view(answer, profile)


@api.post("/applications/{application_id}/draft/{answer_id}/short")
def short_cover_letter(
    application_id: int,
    answer_id: int,
    session: _Session,
    profile: _Profile,
    request: Request,
) -> correct.Answer:
    """Draft a cover letter again in 150 to 200 words, while the candidate waits.

    Refuses non-cover-letter answers and applications not in drafted (409). On Drafting failure
    (502), including a letter over 200 words, the earlier letter stays unchanged.
    """
    watch: Watch | None = request.app.state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    answer = session.get(DraftAnswer, answer_id)
    if answer is None or answer.application_id != application.id:
        raise HTTPException(404, "no such answer")
    if application.state != ApplicationState.DRAFTED:
        raise HTTPException(
            409, f"Application {application_id} is {application.state}, not drafted."
        )
    if answer.kind != COVER_LETTER:
        raise HTTPException(409, f"Answer {answer_id} is not a cover letter.")
    try:
        correct.refuse_earlier(session, application, answer)
    except correct.GateRefused as error:
        raise HTTPException(409, str(error)) from None
    try:
        updated = redraft_short_letter(watch.runner, request.app.state.engine, answer_id, profile)
    except (AgentError, DraftingError) as error:  # these messages hold no candidate data
        raise HTTPException(502, str(error)) from None
    return correct.answer_view(updated, profile)


@api.post("/applications/{application_id}/draft/{answer_id}/formal")
def set_letter_formal(
    application_id: int,
    answer_id: int,
    body: correct.FormalRequest,
    session: _Session,
    profile: _Profile,
) -> correct.Answer:
    """Say a letter's company is very formal, or not: its closing changes, it is not drafted
    again. 404 for no such answer, 409 for a text that is not a letter or whose gate is past."""
    try:
        with session.begin():
            answer = correct.set_formal(session, LOCAL_USER_ID, application_id, answer_id,
                                        body.formal)  # fmt: skip
            return correct.answer_view(answer, profile)
    except correct.NotFound:
        raise HTTPException(404, "no such answer") from None
    except correct.GateRefused as error:
        raise HTTPException(409, str(error)) from None


@api.post("/applications/{application_id}/rewrite")
def rewrite_answers(
    application_id: int,
    body: correct.RewriteRequest,
    profile: _Profile,
    request: Request,
) -> correct.Draft:
    """Draft again the texts that got remarks (or every text with an instruction alone)."""
    watch: Watch | None = request.app.state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    try:
        return correct.rewrite(
            watch.runner, request.app.state.engine, LOCAL_USER_ID, application_id, body, profile
        )
    except correct.NotFound:
        raise HTTPException(404, "no such application or answer") from None
    except (correct.GateRefused, AlreadyRunning) as error:
        raise HTTPException(409, str(error)) from None
    except correct.InvalidPassage as error:
        raise HTTPException(422, str(error)) from None
    except (AgentError, DraftingError) as error:  # these messages hold no candidate data
        raise HTTPException(502, str(error)) from None


@api.post("/applications/{application_id}/generate")
def generate_text(
    application_id: int, body: by_hand.Item, profile: _Profile, request: Request
) -> correct.Draft:
    """Generate a by-hand application's letter, or one answer (applai.apply.by_hand): the draft. 409
    when it is not by hand, was sent, or Drafting runs on it; 502, kept as its draft_error."""
    watch: Watch | None = request.app.state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    engine = request.app.state.engine
    try:
        by_hand.generate(watch.runner, engine, LOCAL_USER_ID, application_id, body, profile)
    except correct.NotFound:
        raise HTTPException(404, "no such application") from None
    except by_hand.NotByHand:
        raise HTTPException(409, by_hand.NOT_BY_HAND) from None
    except AlreadyRunning:
        raise HTTPException(409, f"Application {application_id} is being drafted.") from None
    except (AgentError, DraftingError) as error:  # these messages hold no candidate data
        raise HTTPException(502, str(error)) from None
    with Session(engine) as session:
        return correct.draft(session, LOCAL_USER_ID, application_id, profile)


@api.post("/applications/{application_id}/cv/changes/{change_id}")
def decide_cv_change(
    application_id: int,
    change_id: int,
    body: correct.AnswerRequest,
    session: _Session,
    profile: _Profile,
) -> correct.CvChangeView:
    """Accept, edit (a reword) or reject a CV change, recorded as a label (applai.texts.correct)."""
    try:
        with session.begin():
            change = correct.decide_cv_change(
                session, LOCAL_USER_ID, application_id, change_id, body
            )
            return correct.cv_change_view(change, profile)
    except correct.NotFound:
        raise HTTPException(404, "no such change") from None
    except correct.GateRefused as error:
        raise HTTPException(409, str(error)) from None


@api.post("/applications/{application_id}/cv/headline")
def edit_cv_headline(
    application_id: int, body: correct.HeadlineRequest, session: _Session, profile: _Profile,
    request: Request,
) -> correct.Draft:  # fmt: skip
    """Replace the CV's title line with the candidate's (applai.texts.correct): the draft. 409
    when a rule refuses it, its title line on two lines of the CV among them."""
    data_dir = request.app.state.data_dir
    try:
        with session.begin():
            correct.edit_cv_headline(session, LOCAL_USER_ID, application_id, body, data_dir,
                                     profile)  # fmt: skip
            return correct.draft(session, LOCAL_USER_ID, application_id, profile)
    except correct.NotFound:
        raise HTTPException(404, "no such application") from None
    except correct.GateRefused as error:
        raise HTTPException(409, str(error)) from None


@api.post("/applications/{application_id}/cv/photo")
def switch_cv_photo(
    application_id: int, body: correct.PhotoRequest, session: _Session, profile: _Profile
) -> correct.Draft:
    """Switch the CV's photo between with and without (applai.texts.correct): the draft."""
    try:
        with session.begin():
            correct.switch_cv_photo(session, LOCAL_USER_ID, application_id, body)
            return correct.draft(session, LOCAL_USER_ID, application_id, profile)
    except correct.NotFound:
        raise HTTPException(404, "no such application") from None
    except correct.GateRefused as error:
        raise HTTPException(409, str(error)) from None


@api.post("/applications/{application_id}/answers-checked", status_code=204)
def answers_checked(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Close the answers gate: 409 until every answer is accepted or edited. The fill is
    then planned in the background with the watch's runner (applai.form.filling), and in the demo
    its recorded fill replayed (applai.demo.demo_fill)."""
    try:
        with session.begin():
            correct.check_answers(session, LOCAL_USER_ID, application_id)
    except correct.NotFound:
        raise HTTPException(404, "no such application") from None
    except (correct.GateRefused, TransitionError) as error:
        raise HTTPException(409, str(error)) from None
    watch: Watch | None = request.app.state.watch
    if watch is not None:
        s = request.app.state
        later.add_task(s.plan_fill, s.engine, s.data_dir, watch.runner, application_id, s.clock)


@api.post("/applications/{application_id}/fill", status_code=202)
def plan_again(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Plan an answers_checked application's fill again, after a failure, in the background;
    the form_filler agent fills it at the extension's next ask (applai.form.form_filler)."""
    application = _for_agents(session, application_id)
    if application.state != ApplicationState.ANSWERS_CHECKED:
        raise HTTPException(409, f"Application {application_id} is not waiting for Filling.")
    if copilot.tab_closed(application):
        raise HTTPException(409, copilot.TAB_CLOSED)
    watch: Watch | None = request.app.state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    application.fill_error = application.fill_failed_at = None
    application.form_url_error = application.form_failed_page = None  # a page read before the gate
    application.copilot_by_hand_at = application.copilot_send_unconfirmed_at = None
    application.copilot_send_note = None
    session.commit()
    s = request.app.state
    later.add_task(s.plan_fill, s.engine, s.data_dir, watch.runner, application_id, s.clock)


@api.post("/applications/{application_id}/fill-again", status_code=204)
def fill_again(application_id: int, session: _Session, request: Request) -> None:
    """Ask the form_filler agent to fill a form filled once again, in a new tab, with the same
    plan (applai.form.form_filler); the state stays, and a send authorization is cleared (ADR 0003),
    and fast apply ends: the candidate may have edited the tab (ADR 0012)."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    in_chrome = application.read_in_chrome_at is not None  # LinkedIn's has no form URL
    if (
        application.state not in browser.FILL_AGAIN_STATES
        or application.fill_plan is None
        or (application.form_url is None and not in_chrome)
    ):
        raise HTTPException(409, f"Application {application_id} has no filled form to fill again.")
    if copilot.tab_closed(application):
        raise HTTPException(409, copilot.TAB_CLOSED)
    application.fill_again_at = browser.utc(request.app.state.clock())
    application.fill_error, application.send_authorized_at = None, None
    fast_apply.stop(application, fast_apply.FILL_AGAIN)
    session.commit()


@api.post("/applications/{application_id}/reopen-answers", status_code=204)
def reopen_answers(application_id: int, session: _Session) -> None:
    """Send an application past the answers gate, below validated, back to drafted: its answers
    and CV changes keep their text and decision, its fill and review are forgotten, planned
    again at the next gate, and its send authorization and fast apply end (ADR 0003, 0012).
    409 in any other state, or once another session moved it (orchestrator.move)."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    try:
        move(session, application, ApplicationState.DRAFTED, Actor.CANDIDATE)
    except TransitionError as error:  # nothing written
        raise HTTPException(409, str(error)) from None
    for column in _REOPEN_FORGETS:
        setattr(application, column, None)
    session.commit()


# What a reopen forgets: the fill, its review, the send authorization and fast apply.
_REOPEN_FORGETS = ("fill_plan", "fill_fields", "filled_fields", "fill_choices", "unread_fields",
                   "fill_error", "fill_failed_at", "fill_again_at", "review_problems",
                   "review_error", "send_authorized_at", "fast_apply_at",
                   "fast_apply_stopped")  # fmt: skip


@api.delete("/applications/{application_id}/fast-apply", status_code=204)
def fast_apply_off(application_id: int, session: _Session) -> None:
    """Turn fast apply off for one application, and forget why it stopped (ADR 0012).

    409 once its send is queued (validated, with a send authorization) or done: no route takes
    a send authorization back. One UPDATE, so a send authorized meanwhile is never cleared past.
    """
    queued = and_(
        Application.state == ApplicationState.VALIDATED, Application.send_authorized_at.is_not(None)
    )
    result = session.execute(
        update(Application)
        .where(
            Application.id == application_id,
            Application.user_id == LOCAL_USER_ID,
            Application.state.not_in(SENT_STATES),
            not_(queued),
        )
        .values(fast_apply_at=None, fast_apply_stopped=None)
    )
    session.commit()
    if cast(CursorResult[Any], result).rowcount == 1:
        return
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    raise HTTPException(409, f"Application {application_id} has its send queued or done.")


@api.get("/applications/{application_id}/review")
def read_review(application_id: int, session: _Session, request: Request) -> review_form.FormReview:
    """Filled fields and Review problems for an application."""
    try:
        return review_form.read_review(
            session, LOCAL_USER_ID, application_id, request.app.state.data_dir
        )
    except review_form.NotFound:
        raise HTTPException(404, "no such application") from None


@api.post("/applications/{application_id}/choices/{field}", status_code=204)
def answer_choice(
    application_id: int, field: int, body: choice_answers.AnswerRequest, session: _Session
) -> None:
    """The candidate's answer to a required choice the form_filler left blank: it fills the
    field on « Remplir à nouveau » and is kept as a base answer (applai.form.choice_answers).
    409 for a field not asked, 422 for an answer off its options: nothing is written."""
    try:
        with session.begin():
            choice_answers.answer(session, LOCAL_USER_ID, application_id, field, body.options)
    except choice_answers.Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None


@api.post("/applications/{application_id}/street", status_code=204)
def answer_street(
    application_id: int, body: street_answers.AnswerRequest, session: _Session
) -> None:
    """The candidate's answer to a required street field no source fills: it fills the field on
    « Remplir à nouveau » and is kept as a base answer (applai.form.street_answers). 409 when
    no street is asked, 422 for a blank or too long one: nothing is written."""
    try:
        with session.begin():
            street_answers.answer(session, LOCAL_USER_ID, application_id, body.value)
    except street_answers.Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None


@api.post("/applications/{application_id}/review", status_code=202)
@api.post("/browser/copilot/{application_id}/review", status_code=202)
def retry_review(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Run Review again in the background on a filled application, or on a form filled again
    whose review failed (reviewed, no problems, an error). A copilot application's, from the
    extension's window too, only once its Review failed: its error is taken in one UPDATE, so
    two retries review once."""
    application = _for_agents(session, application_id)
    failed_after_refill = (
        application.state == ApplicationState.REVIEWED
        and application.review_problems is None
        and application.review_error is not None
    )
    waiting = application.state == ApplicationState.FILLED or failed_after_refill
    if not waiting:
        raise HTTPException(409, f"Application {application_id} is not waiting for Review.")
    watch: Watch | None = request.app.state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    failed = Application.review_error.is_not(None) if application.copilot_at else true()
    taken = session.execute(
        update(Application).where(Application.id == application_id, failed).values(
            review_error=None))  # fmt: skip
    session.commit()
    if cast(CursorResult[Any], taken).rowcount != 1:
        raise HTTPException(409, f"Application {application_id} is not waiting for Review.")
    s = request.app.state
    later.add_task(
        review_form.review_in_background,
        s.engine,
        s.data_dir,
        watch.runner,
        application_id,
        s.clock,
    )


@api.get("/applications/{application_id}/screenshot")
def application_screenshot(
    application_id: int, session: _Session, request: Request
) -> FileResponse:
    """Serve the stored screenshot of a filled form, or 404 when absent: a PNG, or the JPEG the
    form_filler agent took (applai.form.form_filler)."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    path = review_form.screenshot_path(request.app.state.data_dir, application_id)
    if path is None:
        raise HTTPException(404, "no screenshot")
    with path.open("rb") as image:
        jpeg = image.read(3) == b"\xff\xd8\xff"
    return FileResponse(path, media_type="image/jpeg" if jpeg else "image/png")


@api.get("/applications/{application_id}/files/{slot}")
def application_file(
    application_id: int, slot: Slot, session: _Session, request: Request
) -> Response:
    """Serve the CV or cover letter PDF attached by an application's fill plan (the CV, attached
    or not), or 404; a by-hand application's letter is laid out from its last version
    (applai.apply.by_hand)."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if application.by_hand_at is not None and slot == COVER_LETTER:
        return _by_hand_letter(session, application, request)
    plan = application.fill_plan or []
    if not any(a.get("kind") == "attach" and a.get("value") == slot for a in plan):
        kept = sent_file(request.app.state.data_dir, application_id, slot)
        if kept is not None:
            return FileResponse(
                kept, media_type="application/pdf", content_disposition_type="inline"
            )
        if slot != CV:  # the CV is shown even when the site keeps its own (copilot.status)
            raise HTTPException(404, f"The fill plan attaches no {slot}.")
    try:
        offer = session.get_one(Offer, application.offer_id)
        found = file_path(request.app.state.data_dir, application_id, slot,
                          letter_language(offer, application))  # fmt: skip
    except ProfileError as error:
        raise HTTPException(500, str(error)) from None
    if found is None:
        raise HTTPException(404, f"No {slot} file.")
    path, name = found
    kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=kind, filename=name, content_disposition_type="inline")


def _by_hand_letter(session: Session, application: Application, request: Request) -> Response:
    """A by-hand application's letter, dated today: 404 before one is generated, 422 over a page."""
    try:
        profile = load_profile(request.app.state.data_dir)
    except ProfileError as error:  # its message holds no value of the profile
        raise HTTPException(500, str(error)) from None
    pdf = by_hand_check.kept_letter(session, request.app.state.data_dir, application)
    if pdf is None:  # not checked as it is now (applai.apply.by_hand_check)
        day = request.app.state.clock().date()
        rendered = by_hand.letter_pdf(session, application, profile, day)
        if rendered is None:
            raise HTTPException(404, "No cover_letter file.")
        if rendered.checks.pages != 1:
            raise HTTPException(422, str(by_hand_check.LetterTooLong(rendered.checks.pages)))
        pdf = rendered.pdf
    offer = session.get_one(Offer, application.offer_id)
    name = cv_name(profile.identity, LETTER_PREFIX[letter_language(offer, application)])
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{name}"'})  # fmt: skip


@api.post("/applications/{application_id}/check")
def check_by_hand(
    application_id: int, body: by_hand_check.CvChoice, profile: _Profile, request: Request
) -> by_hand_check.Checked:
    """« Vérifier » a by-hand application's CV and letter (applai.apply.by_hand_check): the
    problems. 409 when it is not by hand or a check runs, 422 for a CV title refused or a letter
    over a page, 502 when the Review agent fails: then nothing is recorded."""
    s = request.app.state
    if s.watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    try:
        return by_hand_check.check(s.watch.runner, s.engine, s.data_dir, LOCAL_USER_ID,
                                   application_id, body, profile, s.clock().date())  # fmt: skip
    except correct.NotFound:
        raise HTTPException(404, "no such application") from None
    except by_hand.NotByHand:
        raise HTTPException(409, by_hand.NOT_BY_HAND) from None
    except AlreadyRunning:
        raise HTTPException(409, f"Application {application_id} is being checked.") from None
    except (TitleRefused, by_hand_check.LetterTooLong) as error:
        raise HTTPException(422, str(error)) from None
    except CvError as error:  # its message holds no value of the CV source
        raise HTTPException(500, str(error)) from None
    except SentError as error:  # the Review agent's failure: it holds no candidate data
        raise HTTPException(502, str(error)) from None


@api.get("/applications/{application_id}/cv")
def by_hand_cv(
    application_id: int, choice: Annotated[by_hand_check.CvChoice, Query()], session: _Session,
    profile: _Profile, request: Request,
) -> Response:  # fmt: skip
    """A by-hand application's CV for the CV block's choice: the bytes its last check kept while
    made from this choice (applai.apply.by_hand_check), else made as GET /api/cv makes it."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    data_dir = request.app.state.data_dir
    pdf = by_hand_check.kept_file(data_dir, application_id, CV, choice.model_dump())
    if pdf is None:
        return generated_cv(choice.title, choice.contract, choice.lang, choice.photo, profile,
                            request)  # fmt: skip
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{cv_name(profile.identity)}"'})  # fmt: skip


@api.get("/cv")
def generated_cv(
    title: str, contract: Contract, lang: Lang, photo: bool, profile: _Profile, request: Request
) -> Response:
    """Make a CV for this title, contract, language and photo choice, outside any application,
    and return it (applai.texts.cv_generate): nothing is stored."""
    try:
        pdf, name = generate_cv(request.app.state.data_dir, profile, title, contract, lang, photo)
    except TitleRefused as error:
        raise HTTPException(422, str(error)) from None
    except CvError as error:  # its message holds no value of the CV source
        raise HTTPException(500, str(error)) from None
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})  # fmt: skip


def _run_gate(session: Session, action: Callable[[], object]) -> None:
    try:
        with session.begin():
            action()
    except validation.NotFound:
        raise HTTPException(404, "no such application") from None
    except validation.Refused as refused:
        raise HTTPException(409, refused.code) from None
    except TransitionError as error:
        raise HTTPException(409, str(error)) from None


@api.post("/applications/{application_id}/form-checked", status_code=204)
def form_checked(
    application_id: int,
    session: _Session,
    body: validation.FormCheckedRequest | None = None,
) -> None:
    """Record the candidate's form check as a label and move reviewed -> form_checked."""
    req = body or validation.FormCheckedRequest()
    _run_gate(session, lambda: validation.check_form(session, LOCAL_USER_ID, application_id, req))


@api.post("/applications/{application_id}/validate", status_code=204)
def validate_application(application_id: int, session: _Session) -> None:
    """Record final validation as a label and move form_checked -> validated."""
    _run_gate(
        session, lambda: validation.validate_application(session, LOCAL_USER_ID, application_id)
    )


@api.post("/applications/{application_id}/authorize-send", status_code=204)
def authorize_send(application_id: int, session: _Session, request: Request) -> None:
    """Record send authorization for one validated application (ADR 0003)."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if application.state != ApplicationState.VALIDATED:
        raise HTTPException(409, f"Application {application_id} is not validated.")
    if application.fill_again_at is not None:  # authorized on the new tab, once it is filled
        raise HTTPException(409, f"Application {application_id} is being filled again.")
    application.send_authorized_at = browser.utc(request.app.state.clock())
    application.send_error = None
    session.commit()


@api.post("/applications/{application_id}/validate-and-authorize", status_code=204)
def validate_and_authorize(
    application_id: int,
    session: _Session,
    request: Request,
    body: validation.ValidateAndAuthorizeRequest,
) -> None:
    """« Tout est bon, envoyer »: form check, final validation and send authorization, those
    still missing, in one transaction (ADR 0003); a refusal's detail is a message code."""
    now = browser.utc(request.app.state.clock())
    _run_gate(
        session,
        lambda: validation.validate_and_authorize(
            session, LOCAL_USER_ID, application_id, body, now
        ),
    )


@api.post("/applications/{application_id}/sent", status_code=204)
def mark_sent(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Record manual send as a label, move validated -> sent, and write back to Notion."""
    _run_gate(session, lambda: validation.mark_sent(session, LOCAL_USER_ID, application_id))
    s = request.app.state
    later.add_task(notion.write_sent_in_background, s.engine, s.data_dir, application_id)


@api.post("/applications/{application_id}/sent-outside", status_code=204)
def mark_sent_outside(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Record a send the candidate made outside applAI, from any non-terminal state, and write
    back to Notion. It sends nothing and gives the extension nothing to do (ADR 0003)."""
    _run_gate(session, lambda: validation.mark_sent_outside(session, LOCAL_USER_ID, application_id))
    s = request.app.state
    later.add_task(notion.write_sent_in_background, s.engine, s.data_dir, application_id)


def _answered(
    session: Session, request: Request, later: BackgroundTasks, application_id: int, undo: bool
) -> None:
    """Move a sent application to refused, or a refused one back (undo), and nothing else, under
    the write lock so two clicks land one after the other (the second: 409); then Notion follows
    in the background."""
    sent, refused = ApplicationState.SENT, ApplicationState.REFUSED
    start, to = (refused, sent) if undo else (sent, refused)
    with session.begin():
        hold_write_lock(session)
        application = session.get(Application, application_id)
        if application is None or application.user_id != LOCAL_USER_ID:
            raise HTTPException(404, "no such application")
        if application.state != start:  # refused -> sent only: any state -> sent is a send
            raise HTTPException(409, f"Application {application_id} is {application.state}.")
        if not undo and application.refusal_quote is not None:  # confirmed: no notice left
            application.refusal_seen_at = browser.utc(request.app.state.clock())
        if undo:  # not a refusal, says the candidate: no longer shown as one, sure or probable
            application.refusal_quote = application.refusal_received_at = None
        move(session, application, to, Actor.CANDIDATE)
    s = request.app.state
    later.add_task(notion.write_refusal_in_background, s.engine, s.data_dir, application_id)


@api.post("/applications/{application_id}/refusal", status_code=204)
def refuse(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Record the company's no to a sent application: sent -> refused, and Notion follows."""
    _answered(session, request, later, application_id, undo=False)


@api.post("/applications/{application_id}/refusal/seen", status_code=204)
def refusal_seen(
    application_id: int, session: _Session, request: Request, body: refusal_notice.SeenRequest
) -> None:
    """« Vu »: take a refusal read in a mail off the header's notice; the application keeps its
    state. 409 when it is not the refusal now stored."""
    refusal_notice.mark_seen(
        session, LOCAL_USER_ID, application_id, body, browser.utc(request.app.state.clock())
    )


@api.get("/refusals/unseen")
def unseen_refusals(session: _Session) -> list[refusal_notice.Unseen]:
    """The refusals read in a mail that the candidate has not marked seen, newest first."""
    return refusal_notice.unseen(session, LOCAL_USER_ID)


@api.delete("/applications/{application_id}/refusal", status_code=204)
def undo_refusal(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Undo a refusal: refused -> sent, and Notion follows."""
    _answered(session, request, later, application_id, undo=True)


@api.post("/applications/{application_id}/drop", status_code=204)
def drop_application(
    application_id: int,
    session: _Session,
    body: validation.DropRequest,
) -> None:
    """Drop a non-terminal application and record the candidate's reasons as a label."""
    _run_gate(
        session, lambda: validation.drop_application(session, LOCAL_USER_ID, application_id, body)
    )


@api.post("/applications/{application_id}/rescue", status_code=204)
def rescue_application(application_id: int, session: _Session) -> None:
    """« Repêcher »: back to the stage before the drop, as the candidate; it sends nothing, and
    the application passes its gates again (ADR 0003). 409 unless dropped."""
    _run_gate(
        session, lambda: validation.rescue_application(session, LOCAL_USER_ID, application_id)
    )


@api.get("/control")
def control(session: _Session, request: Request) -> Control:
    """Each level's correction rate over its window, and whether it has autonomy (ADR 0004)."""
    try:
        return level_rates(session, LOCAL_USER_ID, request.app.state.data_dir)
    except SettingsError as error:
        raise HTTPException(500, str(error)) from None


@api.get("/costs")
def agent_costs(session: _Session) -> Costs:
    """What the agents cost since the start, from the trace: volumes, averages, per agent."""
    return costs(session, LOCAL_USER_ID)


@api.get("/bench")
def bench() -> BenchResults:
    """Measured public bench entries from bench/results/triage.json, or empty when none yet."""
    try:
        return bench_results()
    except BenchError as error:
        raise HTTPException(500, str(error)) from None


# The type a logo is served with, by file extension; the first type of an extension wins.
_LOGO_TYPES = {suffix: kind for kind, suffix in reversed(IMAGE_TYPES.items())}


@api.get("/logos/{name}")
def logo(name: str, request: Request) -> FileResponse:
    """A company's logo, a file of the data directory's logos/; any other name is a 404."""
    logos = (request.app.state.data_dir / LOGOS_DIR).resolve()
    try:
        path = (logos / name).resolve()  # a link out of logos/ ends up outside it
        is_logo = path.parent == logos and path.is_file()
    except (OSError, ValueError):
        raise HTTPException(status_code=404, detail="no such logo") from None
    kind = _LOGO_TYPES.get(path.suffix.lower())
    if not is_logo or kind is None:
        raise HTTPException(status_code=404, detail="no such logo")
    return FileResponse(path, media_type=kind)


class ScanStarted(BaseModel):
    scan_id: int


def _scanner(request: Request) -> Scanner:
    scanner: Scanner | None = request.app.state.scanner
    if scanner is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    return scanner


_Scanner = Annotated[Scanner, Depends(_scanner)]


@api.get("/scan")
def scan_status(scanner: _Scanner) -> ScanStatus:
    return scanner.status()


@api.get("/services")
def services(request: Request, session: _Session) -> ServicesStatus:
    """The state of every service applAI depends on, by category."""
    s = request.app.state
    return services_status(
        session,
        LOCAL_USER_ID,
        s.data_dir,
        s.clock,
        s.extension_asked_at,
        s.scanner,
        s.watch,
        s.extension_version,
        s.extension_copy_error,
    )


@api.get("/writing-rules")
def list_writing_rules(session: _Session) -> list[correct.WritingRuleView]:
    """The candidate's writing rules, newest first."""
    return correct.writing_rules(session, LOCAL_USER_ID)


@api.post("/writing-rules", status_code=201)
def create_writing_rule(
    body: correct.WritingRuleUpdate, session: _Session
) -> correct.WritingRuleView:
    """Add a general writing rule, one tied to no application."""
    with session.begin():
        return correct.add_writing_rule(session, LOCAL_USER_ID, body)


@api.patch("/writing-rules/{rule_id}")
def update_writing_rule(
    rule_id: int, body: correct.WritingRuleUpdate, session: _Session
) -> correct.WritingRuleView:
    """Edit the text of one writing rule of the candidate."""
    try:
        with session.begin():
            return correct.edit_writing_rule(session, LOCAL_USER_ID, rule_id, body)
    except correct.NotFound:
        raise HTTPException(404, "no such writing rule") from None


@api.delete("/writing-rules/{rule_id}", status_code=204)
def remove_writing_rule(rule_id: int, session: _Session) -> None:
    """Delete one writing rule of the candidate."""
    try:
        with session.begin():
            correct.delete_writing_rule(session, LOCAL_USER_ID, rule_id)
    except correct.NotFound:
        raise HTTPException(404, "no such writing rule") from None


@api.post("/scan", status_code=202)
def start_scan(scanner: _Scanner, force: bool = False) -> ScanStarted:
    """Start a scan by hand: 409 while one runs, 429 too soon after one without errors, unless
    forced."""
    try:
        return ScanStarted(scan_id=scanner.start(force=force))
    except ScanRefused as refused:
        if refused.seconds_left is None:
            raise HTTPException(409, str(refused)) from None
        retry = {"Retry-After": str(refused.seconds_left)}
        raise HTTPException(429, str(refused), headers=retry) from None


@api.post("/scan/stop", status_code=204)
def stop_scan(scanner: _Scanner) -> None:
    """Ask the running scan to stop cleanly after its current item; 409 when none runs."""
    if not scanner.request_stop():
        raise HTTPException(409, "No scan is running.")


# The names applai serve is reached by, on any port: the bind address already limits who connects.
# Any other Host is a page that renamed itself to the app (DNS rebinding), refused with a 400.
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

# The methods that only read: a cross-site page can send them but cannot read the answer.
_READ_METHODS = {"GET", "HEAD", "OPTIONS"}


# The applAI extension's routes (applai.form.browser), whatever the method.
_EXTENSION_PATHS = re.compile(
    r"/api/browser/(pages|apply-links|clicks|forms|fills|sends|tabs|signed-in|locks|copilot|wttj-matches|glassdoor|ats-search)(/.*)?"
)


class SameOriginWrites:
    """Refuses with a 403 any write whose Origin is present and is not http:// + its Host, or
    https:// + it for public_host, the name a hosted demo is reached by behind https.

    A browser sends Origin on a cross-site POST, even from a plain form with no script, so
    another site, or another local server on another port, cannot start a scan or decide on
    an offer. A write without Origin is not from a browser page (curl, tests) and goes through.
    The extension's routes refuse any other Origin than chrome-extension:// + the id in
    settings, whatever the method; without Origin they go through like a write.
    """

    def __init__(self, app: ASGIApp, data_dir: Path, public_host: str | None = None) -> None:
        self.app, self.data_dir = app, data_dir
        self.public_host = public_host.lower() if public_host else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        refusal = None
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            origin, host = headers.get("origin"), headers.get("host", "").lower()
            scheme = "https" if host == self.public_host else "http"
            foreign = origin is not None and origin.lower() != f"{scheme}://{host}"
            if _EXTENSION_PATHS.fullmatch(scope["path"]):
                refusal = self._extension_refusal(origin)
            elif foreign and scope["method"] not in _READ_METHODS:
                refusal = JSONResponse({"detail": "Refused: sent by another site."}, 403)
        if refusal is not None:
            await refusal(scope, receive, send)
            return
        await self.app(scope, receive, send)

    def _extension_refusal(self, origin: str | None) -> JSONResponse | None:
        try:
            extension = extension_id(self.data_dir)
        except SettingsError as error:
            return JSONResponse({"detail": str(error)}, 500)
        if extension is None:
            return JSONResponse({"detail": "Refused: set extension_id in settings.yaml."}, 403)
        # Chrome sends no Origin on the extension's GET; a web page always sends one on a
        # POST and cannot read the answer to a cross-site GET.
        if origin is not None and origin != f"chrome-extension://{extension}":
            return JSONResponse({"detail": "Refused: not sent by the applAI extension."}, 403)
        return None


# The routes that send an application or authorize it (ADR 0003), whatever the method.
_SEND_PATHS = re.compile(
    r"/api/applications/[^/]+/(authorize-send|validate-and-authorize|sent|sent-outside)"
    r"|/api/browser/sends(/.*)?"
    r"|/api/browser/copilot/[^/]+/(fields|saved|sent|unconfirmed|sent-by-hand|by-hand)"
)


class NoSendInDemo:
    """Refuses with a 403 every route that sends an application or authorizes it: the demo
    sends nothing, and the extension never receives a send."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and _SEND_PATHS.fullmatch(scope["path"]):
            refusal = JSONResponse({"detail": "Refused: nothing is sent in the demo."}, 403)
            await refusal(scope, receive, send)
            return
        await self.app(scope, receive, send)


def create_app(
    data_dir: Path,
    frontend_dir: Path = FRONTEND_DIR,
    watch: Watch | None = None,
    clock: Clock = local_now,
    database_dir: Path | None = None,
    backup_dir: Path | None = None,
    demo: bool = False,
    public_host: str | None = None,
) -> FastAPI:
    """The app on the database in database_dir, by default data_dir, serving frontend_dir if
    it exists; backup_dir, by default APPLAI_BACKUP_DIR, keeps the database's copies.

    Given a watch, it scans on schedule and by hand (applai.watch.scan), at the time clock gives.
    In demo mode (applai.demo.demo) it never scans, refuses to send or authorize a send, and serves
    and replays its own forms' fills instead of waiting for the extension (applai.demo.demo_fill).
    Given public_host, the name the demo is hosted at behind https, it also answers that host,
    and takes writes from https:// + it.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        app.state.data_dir = data_dir
        app.state.engine = engine = open_database(database_dir or data_dir, backup_dir)
        trace.interrupt_runs(engine)  # before the scanner starts a run of this process
        if not demo:  # a rule added to the profile while applAI was off
            rescreen_waiting(engine, data_dir)
        app.state.scanner = None
        schedule: supervisor.Schedule | None = None  # the supervisor's, beside the scans'
        app.state.watch, app.state.clock, app.state.extension_asked_at = watch, clock, None
        app.state.extension_version = None  # last X-ApplAI-Extension header from an extension route
        app.state.tabs_posted = None  # when, and the URLs, of the extension's last good post
        app.state.copilot_group_tabs = {}  # application_id -> blank tab id in its group
        app.state.wttj_answered = None  # the scan the extension last answered WTTJ's matches in
        if watch is not None and not demo:
            app.state.scanner = Scanner(
                engine, partial(run_scan, engine, data_dir, watch, LOCAL_USER_ID, clock), clock
            )
            app.state.scanner.start_schedule()
            schedule = supervisor.Schedule(
                partial(supervisor.tick, engine, data_dir, watch.runner, clock)
            )
            schedule.start()
        elif demo:  # no schedule: a visitor starts it
            app.state.scanner = Scanner(engine, demo_fill.demo_scan, clock, scan_times=())
        try:
            yield
        finally:
            if schedule is not None:
                schedule.stop()
            if app.state.scanner is not None:
                app.state.scanner.stop_schedule()
            engine.dispose()

    app = FastAPI(title="applAI", lifespan=lifespan)
    app.state.demo = demo
    app.state.address = None  # applAI's own URL, set by applai serve, for an agent's hook
    app.state.extension_copy_error = None  # why applai serve could not copy the extension
    app.state.plan_fill = demo_fill.fill_in_background if demo else plan_in_background
    # The last added runs first: a request for another host is refused before its Origin is read.
    app.add_middleware(SameOriginWrites, data_dir=data_dir, public_host=public_host)
    if demo:
        app.add_middleware(NoSendInDemo)
    hosts = [*ALLOWED_HOSTS, public_host] if public_host else ALLOWED_HOSTS
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    app.include_router(api)
    app.include_router(browser.router)
    if demo:
        app.include_router(demo_fill.router)
    # Mounted last: the API's routes come first.
    if frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="frontend")
    return app
