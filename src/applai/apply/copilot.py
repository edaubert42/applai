"""Copilot's start (ADR 0014): the offer the candidate has open, sent by the extension with the
language and photo they chose, becomes an application.

start() finds the offer by its URL (applai.watch.notion.same_offer: a LinkedIn job id, else the same
origin, path and query), else by its company and title (applai.watch.mail.same_offer), those of the
page's JSON-LD or those the Offer reader read in it (offers.offer_reader), or creates it, origin
manual, read from the tab's page (a page with no company is refused: duplicates and the quota
need it at once); CLICKS keeps two clicks from creating one offer twice. It refuses the same
offer already sent, by applAI or in the old workflow's Notion (applied_statuses), naming it, and
a dropped application: it is over. Another offer of the same company is company_limits.yaml's job
(applai.offers.quota): a full quota is refused. The click then accepts the offer as the candidate's
decision, a label at the offer level, with no triage; an application already in progress is
taken over instead, never duplicated, and keeps its state. Either way it records the click, its
tab and the choices. A language the profile has no CV source for is refused. The caller starts
form capture and Drafting, or resumes them.

The pipeline hands Drafting pass_answers_gate for reaching drafted (a later page's gate too,
applai.pipeline), and the click on an application already drafted does too: the candidate checks
the answers in their tab, so copilot passes the gate on its own, with no label, and filling
starts. Review runs after its fill (applai.form.review_form) and warns in the window: it stays
filled, and the send stays the candidate's click; one sent before Review's result, or over a
blocking problem, says so in its send's label (ADR 0016).

Before the click, preview() says what the click would do, creating nothing: the offer and
application it would take, the page's language (offer_language), the CV's languages, and the
refusal it would answer. After it, status() says where the application stands, its Review, the
rows code filled that the site's options lack with the labels tried (option_missing) and,
once its fill is planned, the files it attaches, each with the URL that serves it.
"""

import threading
from collections.abc import Collection
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

import httpx2
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from applai.apply.by_hand import BY_HAND
from applai.form import validation
from applai.form.cv_headline import title_line
from applai.form.fill_files import CV, Slot, file_path, letter_language
from applai.form.fill_queue import option_missing
from applai.form.review_form import ReviewProblem
from applai.models import (
    Application,
    CvChange,
    DraftAnswer,
    Label,
    Offer,
    OfferOrigin,
    OfferState,
    StateChange,
)
from applai.offers.offer_reader import MAX_NAME
from applai.offers.quota import QuotaFull, check_accept, check_company
from applai.offers.review import Decision, DecisionRequest, decide
from applai.orchestrator import ENDED_STATES, SENT_STATES, Actor, ApplicationState, move
from applai.profile import ProfileError, load_profile
from applai.texts.correct import ANSWERS_LEVEL, close_gate, word_diff
from applai.texts.cv import Lang, offer_language
from applai.texts.cv_tailoring import UNTAILORED
from applai.texts.drafting import AnswerStatus
from applai.watch import mail
from applai.watch.details import Details, PageError, describe_offer, read_page
from applai.watch.notion import same_offer

NO_OFFER = "Ouvre la page d'une offre : applAI ne trouve ni offre ni entreprise dans celle-ci."
UNREADABLE = "applAI n'a pas pu lire l'offre dans la page."
NO_APPLICATION = "applAI n'a pas de candidature pour cette offre."
TAB_CLOSED = "L'onglet de l'offre est fermé : rouvre l'offre et clique sur « Remplir avec applAI »."
LANGUAGE_CHOSEN = "La candidature est déjà lancée {} : la langue ne change pas en cours de route."
LANGUAGES = {"fr": "en français", "en": "en anglais"}  # as « Pas de CV en anglais » says it
# What the send's label says when it went out before Review's result, or over a blocking problem.
REVIEW_RUNNING, REVIEW_BLOCKING = "review_running", "review_blocking"
type ReviewState = Literal["running", "done", "failed"]
# Held by a click from its read of the known offers to its commit (applai.api.apply): two clicks on
# one new offer, at one URL or at two, would each create it.
CLICKS = threading.Lock()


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
    title: str | None  # the offer's when known, else the page's
    company: str | None
    location: str | None
    contract: str | None
    work_mode: str | None


class File(BaseModel):
    """A file of the application; attached is whether the fill plan attaches it (the CV may
    not be: the site keeps its own); warning is CV tailoring's code (cv_untailored...)."""

    slot: Slot
    name: str
    url: str
    warning: str | None
    attached: bool


class Missing(BaseModel):
    """A field code filled whose rows the site's options lack: its label, the labels tried."""

    label: str
    tried: list[str]


def _missing(application: Application) -> list[Missing]:
    """Each action reported option_missing, with each of its rows then their alternatives."""
    missing: list[Missing] = []
    for action in option_missing(application):
        rows = [action["value"]] if isinstance(action["value"], str) else action["value"]
        more = action.get("alternatives") or [[] for _ in rows]  # aligned with its rows
        tried = [label for row, others in zip(rows, more, strict=True) for label in [row, *others]]
        missing.append(Missing(label=action["label"], tried=tried))
    return missing


class Status(BaseModel):
    offer_id: int
    application_id: int
    state: str
    files: list[File]  # none before the fill is planned
    filled: int | None  # the actions of the fill plan; none before it is planned
    send_unconfirmed: bool = False
    fill_error: str | None = None
    by_hand: bool = False
    sign_in: bool = False  # its tab shows a sign-in page the candidate passes (ADR 0020)
    send_read_error: str | None = None
    cv_error: str | None = None  # why the CV tailoring started at the click failed
    cv_title_line: str | None = None  # applai.form.cv_headline.title_line
    language: str | None  # the choices of the click; none: copilot never took it
    photo: str | None
    failed: Literal["read", "draft", "fill"] | None  # the step whose last run failed
    review: ReviewState | None = None  # of the filled form, none before it is filled (_review)
    problems: list[ReviewProblem] = []  # Review's, blocking ones first
    missing: list[Missing] = []  # the rows no option of the site holds (#1128)


class Duplicate(Exception):
    """The same offer was already sent: the earlier one, its application none for a Notion row."""

    def __init__(self, offer: Offer, application_id: int | None) -> None:
        self.detail: dict[str, Any] = {"duplicate": {
            "offer_id": offer.id, "application_id": application_id,
            "title": offer.title, "company": offer.company}}  # fmt: skip
        super().__init__(f"offer {offer.id} was already sent")


class Refused(Exception):
    """A click that starts nothing, with its French reason; status is the HTTP answer's."""

    def __init__(self, status: int, reason: str) -> None:
        self.status = status
        super().__init__(reason)


def tab_closed(application: Application) -> bool:
    """Whether a copilot application's tab closed and must be reopened from the extension."""
    return application.copilot_at is not None and application.copilot_tab_id is None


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
    """The application the click starts or takes over, and whether it was just created.

    Writes in the caller's session and does not commit. Raises Duplicate, Refused, and
    applai.offers.quota's QuotaFull and QuotaError, or the orchestrator's TransitionError; then the
    caller rolls back and nothing is kept. Logos are downloaded with http.
    """
    same, applications, offer = _known(session, user_id, click.url, _identity(_read(click)))
    application = _taken(session, same, applications, offer, applied_statuses)
    created = application is None
    languages: list[Lang]
    try:
        languages = cv_languages(data_dir)
    except ProfileError:  # Drafting records it on the application, as without copilot
        languages = ["fr", "en"]
    if click.language not in languages:
        raise Refused(422, f"Pas de CV {LANGUAGES[click.language]} dans le profil.")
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
        raise Refused(409, LANGUAGE_CHOSEN.format(LANGUAGES[kept]))
    application.copilot_at, application.copilot_tab_id = now, click.tab_id
    application.copilot_language, application.copilot_photo = click.language, click.photo
    return application, created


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
    same, applications, offer = _known(session, user_id, page.url, _identity(read))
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
    return Preview(
        offer_id=offer.id if offer else None,
        application_id=application.id if application else None,
        state=application.state if application else None,
        offer_language=offer_language(read.title or "", read.description, ("fr", "en")),
        cv_languages=cv_languages(data_dir),
        refusal=refusal,
        **_card(offer, read),
    )


def status(
    session: Session, user_id: int, url: str, data_dir: Path,
    company: str | None = None, title: str | None = None,
) -> Status:  # fmt: skip
    """Where the application of the offer at url, else of this company and title, stands, and
    the files its fill plan attaches, and its CV's title line. Raises Refused (404) when the offer
    has no application, and ProfileError."""
    identity = mail.same_offer(company, title) if company and title else None
    _, applications, offer = _known(session, user_id, url, identity)
    application = applications.get(offer.id) if offer else None
    if application is None:
        raise Refused(404, NO_APPLICATION)
    files = _files(data_dir, application, offer := session.get_one(Offer, application.offer_id))
    return Status(offer_id=application.offer_id, application_id=application.id,
                  cv_title_line=title_line(data_dir, application, offer),
                  state=application.state, send_read_error=application.send_read_error,
                  filled=None if application.fill_plan is None else len(application.fill_plan),
                  send_unconfirmed=application.copilot_send_unconfirmed_at is not None, files=files,
                  fill_error=application.fill_error, sign_in=bool(application.copilot_sign_in_at),
                  by_hand=application.copilot_by_hand_at is not None, cv_error=application.cv_error,
                  language=application.copilot_language, photo=application.copilot_photo,
                  failed=_failed(application), review=_review(application),
                  missing=_missing(application),
                  problems=sorted((ReviewProblem.model_validate(p)
                                   for p in application.review_problems or []),
                                  key=lambda p: p.severity != "blocking"))  # fmt: skip


def _read(page: PageRequest) -> Details:
    """What the page says of its offer; with no company in it (no JSON-LD), the title and the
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


def _failed(application: Application) -> Literal["read", "draft", "fill"] | None:
    """The step of the application's start whose last run failed, the first one."""
    if application.form_agent_error:
        return "read"
    if application.draft_error and application.state == ApplicationState.FORM_CAPTURED:
        return "draft"
    return "fill" if application.fill_error else None


def _review(application: Application) -> ReviewState | None:
    """Where Review of a filled form stands: failed (review_error, for a retry), done (its
    problems), else running; none before the form is filled, once it is sent, and for a fill
    stored before Review ran on copilot (no fill counted, migration 0057): it never will."""
    if application.state != ApplicationState.FILLED or application.fill_count == 0:
        return None
    if application.review_error is not None:
        return "failed"
    return "running" if application.review_problems is None else "done"


def _copilot_app(session: Session, user_id: int, application_id: int) -> Application:
    app = session.get(Application, application_id)
    if app is None or app.user_id != user_id:
        raise Refused(404, "no such application")
    if app.copilot_at is None:
        raise Refused(409, f"Application {application_id} is not a copilot application.")
    return app


def _send_target(session: Session, user_id: int, application_id: int) -> Application | None:
    """The copilot application ready to send, or None when already sent (idempotent)."""
    app = _copilot_app(session, user_id, application_id)
    if app.state in SENT_STATES:
        return None
    by_hand = app.state == ApplicationState.ANSWERS_CHECKED and app.copilot_by_hand_at is not None
    if app.state != ApplicationState.FILLED and not by_hand:
        raise Refused(409, f"Application {application_id} is not ready to send in copilot.")
    return app


def _merge_fields(
    stored: list[dict[str, Any]] | None, page: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Keep each page's read; a read with the same set of labels replaces that page in place."""
    pages, labels, entry = list(stored or []), {f["label"] for f in page}, {"fields": page}
    for index, existing in enumerate(pages):
        if {f["label"] for f in existing["fields"]} == labels:
            pages[index] = entry
            return pages
    return [*pages, entry]


def _answer_field(app: Application, answer: DraftAnswer) -> int | None:
    form, to_fill = app.form_fields or [], app.fields_to_fill
    if len(to_fill) == len(form):
        return answer.field_index if answer.field_index < len(to_fill) else None
    nth = sum(f["label"] == answer.label for f in form[: answer.field_index])
    matches = [i for i, f in enumerate(to_fill) if f["label"] == answer.label]
    return matches[nth] if nth < len(matches) else None


def save_fields(
    session: Session, user_id: int, application_id: int, fields: list[dict[str, Any]]
) -> None:
    """Store one page's fields read before « Suivant » or send on an active copilot application."""
    app = _copilot_app(session, user_id, application_id)
    if app.state in ENDED_STATES:
        raise Refused(409, f"Application {application_id} is already {app.state}.")
    app.copilot_fields = _merge_fields(app.copilot_fields, fields)


def save_edits(
    session: Session, user_id: int, application_id: int, fields: list[dict[str, Any]]
) -> None:
    """Keep the form's own fields saved from the candidate's tab, for « Réessayer »
    (applai.form.filling.with_saved). Never read as corrections: only the send reads those."""
    if (app := _send_target(session, user_id, application_id)) is None:
        return
    labels = {f["label"] for f in app.fields_to_fill}
    page = [f for f in fields if f["label"] in labels]
    if page:
        app.copilot_saved = _merge_fields(app.copilot_saved, page)


def _review_note(application: Application) -> str | None:
    """What the trace says of Review at a send click: still running, or a blocking problem."""
    if _review(application) == "running":
        return REVIEW_RUNNING
    blocking = any(p["severity"] == "blocking" for p in application.review_problems or [])
    return REVIEW_BLOCKING if blocking else None


def record_sent(
    session: Session, user_id: int, application_id: int,
    posted: Any = None, *, read_error: bool = False,
) -> bool:  # fmt: skip
    """Record a candidate's copilot send, corrections and autonomy labels; idempotent if sent."""
    if (app := _send_target(session, user_id, application_id)) is None:
        return False
    if not read_error and (fields := validation.shown_fields(posted)) is not None:
        app.copilot_fields, app.send_read_error = _merge_fields(app.copilot_fields, fields), None
    unread = read_error or app.send_read_error is not None  # this read, or an earlier click's
    # Review never holds the send back (ADR 0016): the trace says it, as of the first click.
    noted = [n for n in (app.copilot_send_note or _review_note(app),) if n]
    app.copilot_send_unconfirmed_at = app.send_authorized_at = app.send_error = None
    app.copilot_send_note = None
    move(session, app, ApplicationState.SENT, Actor.CANDIDATE)
    pages = app.copilot_fields
    shown = None if pages is None or unread else [f for p in pages for f in p["fields"]]
    compared = validation.record_send_corrections(session, app, shown, kept=True)

    def add(level: str, decision: str, correction: bool = False, reasons: list[str] | None = None,
            **more: Any) -> None:  # fmt: skip
        session.add(Label(user_id=user_id, offer_id=app.offer_id, application_id=app.id,
                          level=level, decision=decision, reasons=reasons or [],
                          correction=correction, **more))  # fmt: skip

    add(validation.APPLICATION_LEVEL, "sent", reasons=noted)
    if compared is not None:
        by_field = {at: (filled, sent) for at, _, filled, sent in compared}
        query = select(DraftAnswer).where(DraftAnswer.application_id == app.id)
        for answer in session.scalars(query.order_by(DraftAnswer.field_index, DraftAnswer.id)):
            if (at := _answer_field(app, answer)) is not None and at in by_field:
                filled, sent = by_field[at]
                changed = sent != filled
                diff = word_diff(filled, sent or "") if changed else None
                decision = AnswerStatus.EDITED if changed else AnswerStatus.ACCEPTED
                add(ANSWERS_LEVEL, decision, changed, diff=diff, answer_id=answer.id)
        corrected = any(s != f for _, _, f, s in compared) or app.copilot_by_hand_at is not None
        add(validation.APPLICATION_LEVEL, "validated", corrected)
    session.flush()
    return True


def mark_unconfirmed(
    session: Session, user_id: int, application_id: int, now: datetime,
    posted: Any = None, *, read_error: bool = False,
) -> None:  # fmt: skip
    """Note that the candidate clicked send without seeing a confirmation; keeps state. A failed
    read keeps the pages read so far but marks them incomplete (send_read_error) until a later
    send click reads the last page."""
    if (app := _send_target(session, user_id, application_id)) is None:
        return
    if read_error:
        app.send_read_error = validation.SEND_NOT_READ
    elif (fields := validation.shown_fields(posted)) is not None:
        app.copilot_fields, app.send_read_error = _merge_fields(app.copilot_fields, fields), None
    app.copilot_send_unconfirmed_at = now
    app.copilot_send_note = app.copilot_send_note or _review_note(app)


def finish_by_hand(session: Session, user_id: int, application_id: int, now: datetime) -> None:
    """Allow the candidate to finish a copilot application whose fill failed in their tab."""
    app = _copilot_app(session, user_id, application_id)
    if app.state != ApplicationState.ANSWERS_CHECKED or app.fill_error is None:
        raise Refused(409, f"Application {application_id} has no failed fill to finish by hand.")
    app.copilot_by_hand_at = app.copilot_by_hand_at or now


def cv_languages(data_dir: Path) -> list[Lang]:
    """The languages a CV can be sent in: those the profile has a CV source for, both with a
    fixed CV. Raises ProfileError."""
    sources = load_profile(data_dir).cv_sources
    return cast(list[Lang], list(sources.paths())) if sources else ["fr", "en"]


def _files(data_dir: Path, application: Application, offer: Offer) -> list[File]:
    """The files the application's fill plan attaches, and its CV when the plan does not (the
    site keeps its own), served by applai.api.form; a CV the candidate's choices did not tailor says
    so (applai.texts.cv_tailoring.tailored_pdf)."""
    plan = application.fill_plan or []
    attached = {a["value"] for a in plan if a.get("kind") == "attach"}
    files: list[File] = []
    for slot in cast(list[Slot], [CV, "cover_letter"]):
        if slot != CV and slot not in attached:
            continue
        found = file_path(data_dir, application.id, slot, letter_language(offer, application))
        if found is None:
            continue
        warning = None
        if slot == CV:
            untailored = application.cv_photo is None and load_profile(data_dir).cv_sources
            warning = application.cv_warning or (UNTAILORED if untailored else None)
        url = f"/api/applications/{application.id}/files/{slot}"
        files.append(File(slot=slot, name=found[1], url=url, warning=warning,
                          attached=slot in attached))  # fmt: skip
    return files


def _known(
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
    sent, by applAI or in Notion, and Refused when its application was dropped."""
    for known in same:
        application = applications.get(known.id)
        if application is not None and application.state in SENT_STATES:
            raise Duplicate(known, application.id)
        notion_sent = known.notion_status in applied_statuses
        if application is None and known.origin == OfferOrigin.OLD_WORKFLOW and notion_sent:
            raise Duplicate(known, None)
    application = applications.get(offer.id) if offer else None
    if application is not None and application.state == ApplicationState.DROPPED:
        raise Refused(409, f"Candidature abandonnée le {_dropped_on(session, application)}.")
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
    """The day the application was dropped, as a French date."""
    dropped = session.scalar(
        select(func.max(StateChange.changed_at)).where(
            StateChange.application_id == application.id,
            StateChange.to_state == ApplicationState.DROPPED,
        )
    )
    return (dropped or application.updated_at).strftime("%d/%m/%Y")
