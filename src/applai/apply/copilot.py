"""Copilot's start (ADR 0014): the offer the candidate has open, sent by the extension with the
language and photo they chose, becomes an application.

start() finds the offer by its URL (watch.match.offer.same_offer: a LinkedIn job id, else the same
origin, path and query), else by its company and title (watch.mail.same_offer), those of the
page's JSON-LD or the Offer reader's (offers.offer_reader), or creates it, origin manual, read from
the tab's page (a page with no company is refused: duplicates and the quota need it at once);
CLICKS keeps two clicks from creating one offer twice. It refuses the same offer already sent, by
applAI or in the old workflow's Notion (applied_statuses), naming it, and a dropped application (it
is over). Another offer of the same company is company_limits.yaml's job (offers.quota): a full
quota is refused. The click then accepts the offer as the candidate's decision, a label at the
offer level, with no triage; an application in progress is taken over instead, never duplicated,
but a validated one is refused. Either way it records the click and the choices. A language the
profile has no CV source for is refused. go_on() then gives the application the click's tab and
goes on from its step there, filling everything again in another tab than its own (ADR 0028); the
caller starts what it answers.

The pipeline hands Drafting pass_answers_gate for reaching drafted (a later page's gate too,
applai.pipeline), and the click on an application already drafted does too: the candidate checks
the answers in their tab, so copilot passes the gate on its own, with no label, and filling
starts. Review runs after its fill (applai.form.review_form) and warns in the window: it stays
filled, and the send stays the candidate's click, recorded by applai.apply.copilot_send (ADR 0016).

Before the click, preview() says what the click would do, creating nothing: the offer and
application it would take, the page's language (offer_language), the CV's languages, and the
refusal it would answer. It also gives the earlier applications at the company (offers.earlier)."""

import threading
from collections.abc import Collection
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

import httpx2
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, AlreadyRunning
from applai.apply.by_hand import BY_HAND
from applai.chrome.send_lock import LOCK_FAILED, TAB_LEFT, assign_tab
from applai.database import hold_write_lock
from applai.form.fill_queue import FORM_FILLER, SAVED
from applai.models import (
    TAKEN_OVER,
    Application,
    CvChange,
    DraftAnswer,
    Offer,
    OfferOrigin,
    OfferState,
    StateChange,
    stop,
)
from applai.offers.earlier import EarlierApplication, earlier_finder
from applai.offers.offer_reader import MAX_NAME
from applai.offers.quota import QuotaFull, check_accept, check_company
from applai.offers.review import Decision, DecisionRequest, decide
from applai.orchestrator import SENT_STATES, Actor, ApplicationState, move
from applai.profile import ProfileError, load_profile
from applai.texts import form_reader
from applai.texts.correct import close_gate
from applai.texts.cv import Lang, offer_language
from applai.texts.draft.answer import AnswerStatus
from applai.texts.draft.fields import last_page
from applai.watch import mail
from applai.watch.details import PageError, describe_offer
from applai.watch.match.offer import same_offer
from applai.watch.page.content import Details, read_page

NO_OFFER = "refused_no_offer"  # the codes the extension words (extension/locales)
UNREADABLE = "refused_unreadable"
TAB_CLOSED = "refused_tab_closed"  # the web app words it too (frontend/src/locales)
FILLING, VALIDATED = "refused_filling", "refused_validated"
TAKEN = "Candidature reprise en main dans son onglet : aucun agent d'applAI n'y travaille."
UNFILLED = (
    ApplicationState.CREATED,
    ApplicationState.FORM_CAPTURED,
    ApplicationState.DRAFTED,
    ApplicationState.ANSWERS_CHECKED,
)
LANGUAGE_CHOSEN = {"fr": "refused_language_chosen:fr", "en": "refused_language_chosen:en"}
NO_CV = {"fr": "refused_no_cv:fr", "en": "refused_no_cv:en"}
DROPPED_ON = "refused_dropped_on"  # then ":" and the day
# Held by a click from its read of the known offers to its commit (applai.api.apply): two clicks on
# one new offer, at one URL or at two, would each create it.
CLICKS = threading.Lock()
type Then = Literal["read", "draft", "plan"] | None  # what the caller of go_on starts


class PageRequest(BaseModel):
    """The tab's URL and page, as the extension's window sends them before any click."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(max_length=2000)
    html: str
    # The Offer reader's (applai.offers.offer_reader), used when the page gives no company.
    title: str | None = Field(default=None, min_length=1, max_length=MAX_NAME)
    company: str | None = Field(default=None, min_length=1, max_length=MAX_NAME)

    @field_validator("url")
    @classmethod
    def _http(cls, url: str) -> str:
        parts = urlsplit(url.strip())
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("the offer's URL starts with http:// or https://")
        return url.strip()


class CopilotRequest(PageRequest):
    """The extension's click: the tab's URL and page, the tab, and the candidate's choices."""

    tab_id: int = Field(ge=0)
    language: Literal["fr", "en"]
    photo: Literal["auto", "with", "without"]


class Started(BaseModel):
    offer_id: int
    application_id: int


class Refusal(BaseModel):
    """What the click would answer instead of starting: its HTTP status and detail."""

    status: int
    detail: Any


class Preview(BaseModel):
    """What a click on the page would do: the offer and application it takes, if known."""

    offer_id: int | None
    application_id: int | None
    state: str | None  # the application's
    offer_language: Lang  # found in the page's text
    cv_languages: list[Lang]
    refusal: Refusal | None
    earlier_application: EarlierApplication | None  # at the company, as To review's card says it
    title: str | None  # the offer's when known, else the page's
    company: str | None
    location: str | None
    contract: str | None
    work_mode: str | None


class Duplicate(Exception):
    """The same offer was already sent: the earlier one, its application none for a Notion row."""

    def __init__(self, offer: Offer, application_id: int | None) -> None:
        self.detail: dict[str, Any] = {"duplicate": {
            "offer_id": offer.id, "application_id": application_id,
            "title": offer.title, "company": offer.company}}  # fmt: skip
        super().__init__(f"offer {offer.id} was already sent")


class Refused(Exception):
    """A click that starts nothing, with its reason; status is the HTTP answer's."""

    def __init__(self, status: int, reason: str) -> None:
        self.status = status
        super().__init__(reason)


def fill_failed(application: Application) -> bool:
    """Whether a click fills the application again, in its own tab too: its fill failed, or the
    tab of its filled form closed (fill_error says either)."""
    planned = application.fill_plan is not None
    filled = application.state == ApplicationState.FILLED and planned
    checked = application.state == ApplicationState.ANSWERS_CHECKED
    return application.fill_error is not None and (checked or filled)


def no_filler(
    runner: AgentRunner, application: Application, tab_id: int
) -> AbstractContextManager[object]:
    """Keep the form_filler off an application given another tab, or filled again, until the
    caller's block committed go_on: a run then reads the tab given. Refused while it works."""
    if application.copilot_tab_id == tab_id and not fill_failed(application):
        return nullcontext()
    try:
        return runner.lock(FORM_FILLER, application_id=application.id)
    except AlreadyRunning:
        raise Refused(409, FILLING) from None


def go_on(session: Session, application: Application, tab_id: int, now: datetime) -> Then:
    """Go on with a copilot application from its step, in the tab given (ADR 0028), in the
    caller's transaction and no_filler's block: what the caller starts once it is committed, a
    read, a Drafting or a plan, none when nothing is to start or what runs goes on.

    A step that failed starts again; a drafted application passes its answers gate. In another
    tab, everything is filled again, a filled form by the form_filler at its next ask; in the
    same one, only a fill that failed. The ask for its tab (applai.apply.copilot_tab) ends."""
    application.resume_asked_at = None
    another, failed = application.copilot_tab_id != tab_id, fill_failed(application)
    unread = application.form_agent_error is not None and form_reader.to_read(application)
    if another:
        _give_tab(session, application, tab_id)
    state = application.state
    if state == ApplicationState.CREATED and (another or unread):
        application.form_agent_error = application.form_agent_reason = None
        if another or application.fill_error in (LOCK_FAILED, TAB_LEFT):
            application.fill_error = application.fill_failed_at = None
        if another and application.form_url is not None:  # else it says how the URL step ended
            application.form_url_error = None
        return "read" if unread else None
    if state == ApplicationState.FORM_CAPTURED and application.draft_error:
        return "draft"
    if state == ApplicationState.DRAFTED:
        return "plan" if pass_answers_gate(session, application) else None
    if state == ApplicationState.ANSWERS_CHECKED and failed:
        application.fill_error = application.fill_failed_at = None
        application.fill_plan = application.fill_fields = None
        if not another:
            application.copilot_by_hand_at = application.copilot_send_unconfirmed_at = None
            application.copilot_send_note = None
            application.code_fill_reports = None  # the new plan is not code's first fill
        return "plan"
    planned = application.fill_plan is not None  # else nothing could fill it again
    if state == ApplicationState.FILLED and planned and (another or failed):
        application.fill_error = application.fill_failed_at = None
        application.fill_again_at = now
    return None


def _give_tab(session: Session, application: Application, tab_id: int) -> None:
    """Make another tab the application's: what the old one held no longer counts, but a send not
    confirmed there, still asked about with what was read at its click. Past created the tab is
    locked at once: the old one closing is no failure, and code types only in a locked tab."""
    application.copilot_tab_id = tab_id
    application.copilot_step_at = application.copilot_google_at = None
    application.copilot_sign_in_at = application.copilot_by_hand_at = None
    if application.copilot_send_unconfirmed_at is None:
        application.copilot_fields = None
    stop(application, TAKEN_OVER)
    if application.state == ApplicationState.CREATED:
        # Else the old tab closed, a form_reader still in it, would fail the new one's fill.
        application.lock_tab = application.lock_set_at = None
        return
    if application.state in (ApplicationState.REVIEWED, ApplicationState.FORM_CHECKED):
        move(session, application, ApplicationState.FILLED, Actor.CANDIDATE)
    if application.state in UNFILLED and application.code_read:
        # A form in several pages opens on its first, and code fills the last: the form_filler's.
        first = last_page(application.form_fields) in (None, 1)
        marks = {SAVED: "typed"} if application.copilot_saved else {}
        application.code_fill_reports = marks if first else None
    assign_tab(application, tab_id)


def start(
    session: Session,
    user_id: int,
    click: CopilotRequest,
    data_dir: Path,
    http: httpx2.Client,
    applied_statuses: Collection[str],
    now: datetime,
    min_score: int,
) -> tuple[Application, bool]:
    """The application the click starts or takes over, and whether it was just created; go_on
    then gives it the click's tab.

    Writes in the caller's session and does not commit. One taken over is read again under the
    database's write lock, as a report, a send or a validation left it meanwhile. Raises
    Duplicate, Refused, and applai.offers.quota's QuotaFull and QuotaError, or the orchestrator's
    TransitionError; then the caller rolls back and nothing is kept. Logos are downloaded with
    http."""
    same, applications, offer = known(session, user_id, click.url, _identity(_read(click)))
    application = _taken(session, same, applications, offer, applied_statuses)
    created = application is None
    if application is not None:
        hold_write_lock(session)
        session.refresh(application)
        _taken(session, same, applications, offer, applied_statuses)
    languages: list[Lang]
    try:
        languages = cv_languages(data_dir)
    except ProfileError:  # Drafting records it on the application, as without copilot
        languages = ["fr", "en"]
    if click.language not in languages:
        raise Refused(422, NO_CV[click.language])
    if application is None:
        if offer is None:
            offer = _new_offer(session, user_id, click, data_dir, http)
        elif offer.origin == OfferOrigin.OLD_WORKFLOW and offer.state == OfferState.NEW:
            _describe(session, offer, click, data_dir, http)  # Notion gave no description
        check_accept(session, user_id, offer.id, data_dir, applied_statuses, now)
        decide(session, user_id, offer.id, DecisionRequest(decision=Decision.INTERESTED), min_score)
        application = session.scalars(
            select(Application).where(Application.offer_id == offer.id)
        ).one()
    kept = application.copilot_language  # drafted without one: in the offer's (offer_language)
    if not created and kept is None and application.state != ApplicationState.CREATED:
        offer = session.get_one(Offer, application.offer_id)
        kept = offer_language(offer.title, offer.description, ("fr", "en"))  # as drafting's
    if not created and kept not in (None, click.language):
        raise Refused(409, LANGUAGE_CHOSEN[kept])
    if application.copilot_taken_over_at is not None:
        start_again(application)
    application.copilot_at = now
    application.copilot_language, application.copilot_photo = click.language, click.photo
    return application, created


def start_again(application: Application) -> None:
    """A click on an application taken over asks applAI to fill it again: what the takeover ended
    starts as after a failure, the CV tailoring too, before a fill (the caller clears cv_error)."""
    state = application.state
    if application.cv_photo is None and (state in UNFILLED or fill_failed(application)):
        application.cv_error = "interrupted_tailoring"
    if state in UNFILLED:
        application.copilot_taken_over_at = None
        if state == ApplicationState.FORM_CAPTURED:
            application.draft_error = "interrupted_drafting"
        application.fill_error = LOCK_FAILED if state == ApplicationState.ANSWERS_CHECKED else None


def pass_answers_gate(session: Session, application: Application) -> bool:
    """Close a drafted application's answers gate if copilot took it, accepting its pending
    answers and CV changes with no label; a missing answer stays missing, its field left blank
    by Filling, and the judge's warnings are not read. Whether the gate was passed."""
    if application.copilot_at is None:
        return False
    answers = select(DraftAnswer).where(DraftAnswer.application_id == application.id)
    changes = select(CvChange).where(CvChange.application_id == application.id)
    for row in [*session.scalars(answers), *session.scalars(changes)]:
        if row.status == AnswerStatus.PENDING:
            row.status = AnswerStatus.ACCEPTED
    close_gate(session, application, Actor.COPILOT)
    return True


def preview(
    session: Session,
    user_id: int,
    page: PageRequest,
    data_dir: Path,
    applied_statuses: Collection[str],
    now: datetime,
) -> Preview:
    """What a click on the page would do, creating nothing. Raises ProfileError and
    applai.offers.quota's QuotaError, as the click does."""
    read = _read(page)
    same, applications, offer = known(session, user_id, page.url, _identity(read))
    application = applications.get(offer.id) if offer else None
    refusal = None
    try:
        if _taken(session, same, applications, offer, applied_statuses) is None:
            if offer is None and not read.company:
                raise Refused(404, NO_OFFER)
            company = offer.company if offer else cast(str, read.company)
            check_company(session, user_id, company, data_dir, applied_statuses, now)
    except Duplicate as duplicate:
        refusal = Refusal(status=409, detail=duplicate.detail)
    except Refused as refused:
        refusal = Refusal(status=refused.status, detail=str(refused))
    except QuotaFull as full:  # the same detail as the click's (applai.api.apply)
        refusal = Refusal(status=409, detail=full.quota.model_dump(mode="json"))
    card = _card(offer, read)
    find = earlier_finder(session, user_id, applied_statuses)
    return Preview(
        offer_id=offer.id if offer else None,
        application_id=application.id if application else None,
        state=application.state if application else None,
        offer_language=offer_language(read.title or "", read.description, ("fr", "en")),
        cv_languages=cv_languages(data_dir),
        refusal=refusal,
        earlier_application=find(card["company"], offer.id if offer else None),
        **card,
    )


def _read(page: PageRequest) -> Details:
    """What the page says of its offer; with no company in it (read_page), the title and the
    company the Offer reader read in it, when the window sends them."""
    read = read_page(page.html)
    if read.company or not page.company:
        return read
    return replace(read, title=page.title or read.title, company=page.company)


def _identity(read: Details) -> str | None:
    """What makes the page's offer the same as a known one at another URL (mail.same_offer)."""
    return mail.same_offer(read.company, read.title) if read.company and read.title else None


def _card(offer: Offer | None, read: Details) -> dict[str, str | None]:
    """What the window shows of the offer: the known offer's, else what the page says."""
    source, names = offer or read, ("title", "company", "location", "contract", "work_mode")
    return {name: getattr(source, name) for name in names}


def cv_languages(data_dir: Path) -> list[Lang]:
    """The languages a CV can be sent in: those the profile has a CV source for, both with a
    fixed CV. Raises ProfileError."""
    sources = load_profile(data_dir).cv_sources
    return cast(list[Lang], list(sources.paths())) if sources else ["fr", "en"]


def known(
    session: Session, user_id: int, url: str, identity: str | None = None
) -> tuple[list[Offer], dict[int, Application], Offer | None]:
    """The user's offers that are the offer at url (same_offer), else those with its identity
    (mail.same_offer: the same company and title), oldest first, their applications by offer,
    and the one a click takes: an offer with an application first, then the exact URL, then the
    oldest; none for an unknown offer."""
    known = select(Offer.id, Offer.url, Offer.company, Offer.title)
    rows = session.execute(known.where(Offer.user_id == user_id)).all()
    ids = [offer_id for offer_id, known, _, _ in rows if same_offer(known, url)]
    if not ids and identity is not None:
        ids = [offer_id for offer_id, _, company, title in rows
               if mail.same_offer(company, title) == identity]  # fmt: skip
    same = list(session.scalars(select(Offer).where(Offer.id.in_(ids)).order_by(Offer.id)))
    applications = {a.offer_id: a for a in session.scalars(
        select(Application).where(Application.offer_id.in_(ids)))}  # fmt: skip
    offer = min(same, key=lambda o: (o.id not in applications, o.url != url), default=None)
    return same, applications, offer


def _taken(
    session: Session,
    same: list[Offer],
    applications: dict[int, Application],
    offer: Offer | None,
    applied_statuses: Collection[str],
) -> Application | None:
    """The application a click takes over, if any. Raises Duplicate when the offer was already
    sent, by applAI or in Notion, and Refused when its application was dropped or validated."""
    for known in same:
        application = applications.get(known.id)
        if application is not None and application.state in SENT_STATES:
            raise Duplicate(known, application.id)
        notion_sent = known.notion_status in applied_statuses
        if application is None and known.origin == OfferOrigin.OLD_WORKFLOW and notion_sent:
            raise Duplicate(known, None)
    application = applications.get(offer.id) if offer else None
    if application is not None and application.state == ApplicationState.DROPPED:
        raise Refused(409, f"{DROPPED_ON}:{_dropped_on(session, application)}")
    if application is not None and application.state == ApplicationState.VALIDATED:
        raise Refused(409, VALIDATED)  # applAI may be about to send it (ADR 0003)
    if application is not None and application.by_hand_at is not None:
        raise Refused(409, BY_HAND)  # the candidate applies to it themselves (applai.apply.by_hand)
    return application


def _new_offer(
    session: Session, user_id: int, click: CopilotRequest, data_dir: Path, http: httpx2.Client
) -> Offer:
    """The offer at the click's URL, origin manual, read from its page and described."""
    page = _read(click)
    if not page.company:
        raise Refused(404, NO_OFFER)
    offer = Offer(user_id=user_id, url=click.url, title=page.title or click.url,
                  company=page.company, origin=OfferOrigin.MANUAL)  # fmt: skip
    session.add(offer)
    session.flush()
    _describe(session, offer, click, data_dir, http)
    return offer


def _describe(
    session: Session, offer: Offer, click: CopilotRequest, data_dir: Path, http: httpx2.Client
) -> None:
    """Describe the offer from the click's page; a page with no text, or Google's consent page,
    is Refused (422): the caller rolls the offer back."""
    try:
        describe_offer(session, offer, data_dir, http, html=click.html)
    except PageError:
        raise Refused(422, UNREADABLE) from None


def _dropped_on(session: Session, application: Application) -> str:
    """The day the application was dropped, as an ISO date."""
    dropped = session.scalar(
        select(func.max(StateChange.changed_at)).where(
            StateChange.application_id == application.id,
            StateChange.to_state == ApplicationState.DROPPED,
        )
    )
    return (dropped or application.updated_at).strftime("%Y-%m-%d")
