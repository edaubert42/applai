"""What the extension's window reads of a copilot application after the click (ADR 0014).

GET /api/browser/copilot is status(), the company contact (applai.offers.company_contact) and the
rows the site lacks. status() says where the application stands, its Review and, once its fill is
planned, the files it attaches, each with the URL that serves it. review_state says where Review
of its filled form stands, for the window and for the send's note (applai.apply.copilot_send)."""

from pathlib import Path
from typing import Any, Literal, cast

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.apply.copilot import Refused, known
from applai.form.cv_headline import shown_intro, title_line
from applai.form.fill_files import CV, Slot, file_path, letter_language
from applai.form.fill_queue import Missing, missing_rows
from applai.form.review.problems import ReviewProblem
from applai.models import LOCAL_USER_ID, REVIEW_STOPPED, Application, Offer, Triage
from applai.offers import company_contact
from applai.orchestrator import ENDED_STATES, ApplicationState
from applai.profile import ProfileError, load_profile
from applai.texts.capture import LINKEDIN_NO_LINK, WAITING
from applai.texts.cv_tailoring import UNTAILORED
from applai.texts.draft.answer import COVER_LETTER
from applai.texts.pdf.cv_source import CvError
from applai.watch import mail

router = APIRouter(prefix="/api")
NO_APPLICATION = "applAI n'a pas de candidature pour cette offre."
type ReviewState = Literal["running", "done", "failed", "stopped"]
type FormState = Literal["looked_for", "not_found", "closed", "opening", "prepared", "failed"]


class File(BaseModel):
    """A file of the application; attached is whether the fill plan attaches it (the CV may
    not be: the site keeps its own); warning is cv_untailored for a CV not tailored."""

    slot: Slot
    name: str
    url: str
    warning: str | None
    attached: bool


class OfferShown(BaseModel):
    """The offer of an application copilot has not taken, as applAI knows it: its Triage card's
    score, mission, pros and cons, none without a card; form says where its form stands (_form)."""

    title: str
    company: str
    score: int | None = None
    mission: list[str] = []
    pros: list[dict[str, Any]] = []
    cons: list[dict[str, Any]] = []
    form: FormState


class Status(BaseModel):
    offer_id: int
    application_id: int
    state: str
    location: str | None = None  # this, work_mode and contract: the offer's
    work_mode: str | None = None
    contract: str | None = None
    files: list[File]  # none before the fill is planned
    filled: int | None  # the actions of the fill plan; none before it is planned
    send_unconfirmed: bool = False
    fill_error: str | None = None
    filling_again: bool = False  # a filled form asked to fill again, until that fill ends
    by_hand: bool = False
    sign_in: bool = False  # its tab shows a sign-in page the candidate passes (ADR 0020)
    send_read_error: str | None = None
    cv_error: str | None = None  # why the CV tailoring started at the click failed
    cv_title_line: str | None = None  # applai.form.cv_headline.title_line
    cv_intro: str | None = None  # applai.form.cv_headline.shown_intro
    language: str | None  # the choices of the click; none: copilot never took it
    photo: str | None
    taken_over: bool = False  # by the candidate, in this tab: no agent goes on by itself
    by_code: bool  # code fills the page: an answer adjusted later reaches it by itself
    fill_count: int = 0  # the fills stored: a later one attached the files rendered before it
    letter_with_cv: bool = False  # in one field: either file attached alone takes the other's place
    failed: Literal["read", "draft", "fill"] | None  # the step whose last run failed
    review: ReviewState | None = None  # of the filled form, none before it is filled (review_state)
    problems: list[ReviewProblem] = []  # Review's, blocking ones first
    offer: OfferShown | None = None  # while the application is untaken
    # Of a person already in touch with the candidate; none untaken, and once ended.
    contact: company_contact.Shown | None = None


class CopilotStatus(Status):
    """copilot's status, with the rows code filled that no option of the site holds (#1128)."""

    missing: list[Missing]


@router.get("/browser/copilot")
def copilot_status(
    url: str, request: Request, company: str | None = None, title: str | None = None
) -> CopilotStatus:
    """Where the application of the offer at url, else of this company and title, stands, the
    files its fill plan attaches, each with the URL that serves it, the rows the site lacks
    (missing_rows) and its company contact; 404 when the offer has no application."""
    s = request.app.state
    try:
        with Session(s.engine) as session:
            found = status(session, LOCAL_USER_ID, url, s.data_dir, company, title)
            missing = missing_rows(session.get_one(Application, found.application_id))
    except Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None
    except (ProfileError, CvError) as error:  # their messages quote no value
        raise HTTPException(500, str(error)) from None
    runner = s.watch.runner if s.watch is not None else None
    found.contact = company_contact.shown(s.engine, runner, found.application_id)
    return CopilotStatus(**dict(found), missing=missing)


def status(
    session: Session, user_id: int, url: str, data_dir: Path,
    company: str | None = None, title: str | None = None,
) -> Status:  # fmt: skip
    """Where the application of the offer at url, else of this company and title, stands, and
    the files its fill plan attaches, its CV's title line and intro. Raises Refused (404) when
    the offer has no application, and ProfileError."""
    identity = mail.same_offer(company, title) if company and title else None
    _, applications, offer = known(session, user_id, url, identity)
    application = applications.get(offer.id) if offer else None
    if application is None:
        raise Refused(404, NO_APPLICATION)
    files = _files(data_dir, application, offer := session.get_one(Offer, application.offer_id))
    return Status(offer_id=application.offer_id, application_id=application.id,
                  location=offer.location, work_mode=offer.work_mode, contract=offer.contract,
                  cv_title_line=title_line(data_dir, application, offer), state=application.state,
                  cv_intro=shown_intro(session, data_dir, application, offer),
                  send_read_error=application.send_read_error,
                  filled=None if application.fill_plan is None else len(application.fill_plan),
                  send_unconfirmed=application.copilot_send_unconfirmed_at is not None, files=files,
                  fill_error=application.fill_error, sign_in=bool(application.copilot_sign_in_at),
                  filling_again=application.fill_again_at is not None,
                  by_hand=application.copilot_by_hand_at is not None, cv_error=application.cv_error,
                  language=application.copilot_language, photo=application.copilot_photo,
                  taken_over=application.copilot_taken_over_at is not None,
                  by_code=application.code_read, fill_count=application.fill_count,
                  letter_with_cv=_together(application.fill_plan or []),
                  failed=_failed(application), review=review_state(application),
                  offer=_offer(session, application, offer) if untaken(application) else None,
                  problems=sorted((ReviewProblem.model_validate(p)
                                   for p in application.review_problems or []),
                                  key=lambda p: p.severity != "blocking"))  # fmt: skip


def untaken(application: Application) -> bool:
    """Whether the application goes on with neither copilot nor the candidate by hand: the side
    panel shows its offer, whose page « Postuler » opens (applai.api.notifications)."""
    ours = application.copilot_at is None and application.by_hand_at is None
    return ours and application.state not in ENDED_STATES


def _offer(session: Session, application: Application, offer: Offer) -> OfferShown:
    triage = session.scalar(select(Triage).where(Triage.offer_id == offer.id))
    card = triage.card() if triage else {}
    form = _form(application, offer)
    return OfferShown.model_validate(
        {"title": offer.title, "company": offer.company, "form": form} | card
    )


def _form(application: Application, offer: Offer) -> FormState:
    """Where the form of an untaken application stands: its URL looked for, not found (the
    candidate pastes it), or not coming, the site having closed the offer; else its tab asked for
    (applai.apply.copilot_tab), or prepared: with no tab asked, the agents read and fill it,
    failed once a step of theirs did."""
    error, asked = application.form_url_error, application.tab_asked_at is not None
    otherwise: FormState = "failed" if _failed(application) else "prepared"
    if application.state != ApplicationState.CREATED:
        return otherwise
    if application.form_url is None and error != LINKEDIN_NO_LINK:  # LinkedIn's: Easy Apply
        if offer.closed_at is not None:
            return "closed"
        if error is None or error in WAITING:
            return "looked_for"
        if asked:
            return "not_found"
    return "opening" if asked else otherwise


def _together(plan: list[dict[str, Any]]) -> bool:
    """Whether the plan attaches the CV and the letter to one field."""
    at = [(a["field"], a["value"]) for a in plan if a.get("kind") == "attach"]
    return any((field, CV) in at for field, slot in at if slot == COVER_LETTER)


def _failed(application: Application) -> Literal["read", "draft", "fill"] | None:
    """The step of the application's start whose last run failed, the first one."""
    if application.form_agent_error and application.state == ApplicationState.CREATED:
        return "read"  # past created, a form read again before copilot took it
    if application.draft_error and application.state == ApplicationState.FORM_CAPTURED:
        return "draft"
    return "fill" if application.fill_error else None


def review_state(application: Application) -> ReviewState | None:
    """Where Review of a filled form stands: failed (review_error, for a retry), stopped (the
    takeover ended it, for a retry too), done (its problems), else running; none before the form is
    filled, once it is sent, and for a fill stored before Review ran on copilot (no fill counted,
    migration 0057): it never will."""
    if application.state != ApplicationState.FILLED or application.fill_count == 0:
        return None
    if application.review_error is not None:
        return "stopped" if application.review_error == REVIEW_STOPPED else "failed"
    return "running" if application.review_problems is None else "done"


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
            untailored = untailored or (application.cv_warning or "").startswith(UNTAILORED)
            warning = UNTAILORED if untailored else None
        url = f"/api/applications/{application.id}/files/{slot}"
        files.append(File(slot=slot, name=found[1], url=url, warning=warning,
                          attached=slot in attached))  # fmt: skip
    return files
