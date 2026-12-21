"""The routes of the other ways to apply: copilot, by hand, fast apply."""

# The helpers the modules share keep their underscore, as in app.py before the split.
# pyright: reportPrivateUsage=false

from collections.abc import Callable
from contextlib import nullcontext
from typing import Annotated, Any, cast

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import CursorResult, and_, not_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from applai.agents import AgentError, AlreadyRunning
from applai.api import browser
from applai.api.deps import _MinScore, _Profile, _Session
from applai.api.offers import NewOffer
from applai.api.texts import _start_drafting, _start_reader, generated_cv
from applai.apply import by_hand, by_hand_check, copilot, copilot_infos, copilot_tab
from applai.chrome.extension import record_extension_version
from applai.chrome.send_lock import LOCK_FAILED, TAB_LEFT
from applai.form import cv_headline, validation
from applai.form.fill_files import CV
from applai.form.fill_queue import FORM_FILLER, Missing, missing_rows
from applai.form.sent import SentError
from applai.models import LOCAL_USER_ID, Application
from applai.models.base import utc
from applai.offers import offer_reader
from applai.offers.quota import QuotaError, QuotaFull
from applai.orchestrator import SENT_STATES, ApplicationState, TransitionError
from applai.pipeline import cv_tailoring
from applai.pipeline.drafting import draft_in_background
from applai.profile import ProfileError
from applai.texts import correct, form_reader
from applai.texts.capture import find_form
from applai.texts.cv import CvError, cv_name
from applai.texts.cv_generate import TitleRefused
from applai.texts.drafting import DraftingError
from applai.watch import notion
from applai.watch.scan import Watch

router = APIRouter(prefix="/api")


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


@router.post("/by-hand", status_code=201)
def add_by_hand(body: ByHandRequest, session: _Session, request: Request) -> by_hand.Added:
    """Add a by-hand application (apply.by_hand): its offer read at once and accepted, no agent
    run on it. 422 in French when the page cannot be read: the candidate pastes its text; 409
    when the offer already has an application, naming it."""
    s = request.app.state
    watch: Watch | None = s.watch
    pasted = (body.title or "", body.company or "", body.text) if body.text else None
    try:
        added = by_hand.add(session, LOCAL_USER_ID, body.url, pasted, s.data_dir,
                            watch and watch.http, utc(s.clock()))  # fmt: skip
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


@router.post(
    "/browser/code-fills/{application_id}/tab",
    status_code=202,
    dependencies=[Depends(record_extension_version)],
)
def code_fill_tab(
    application_id: int, body: copilot_tab.TabOpened, request: Request, later: BackgroundTasks
) -> copilot.Started:
    """The tab the extension opened for a listed application (applai.apply.copilot_tab): its CV
    is tailored at once, as at the click, and a failure is kept as its cv_error."""
    s = request.app.state
    if s.demo:
        raise HTTPException(403, "Refused: copilot fills nothing in the demo.")
    watch: Watch | None = s.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    tailoring = None
    try:
        with Session(s.engine) as session, session.begin():
            app = copilot_tab.open_tab(session, application_id, body.tab_id, utc(s.clock()))
            tailoring = cv_tailoring.lock_at_click(watch.runner, app)
            started = copilot.Started(offer_id=app.offer_id, application_id=app.id)
    except BaseException:  # nothing written, and no background task releases the lock
        if tailoring is not None:
            tailoring.release()
        raise
    if tailoring is not None:
        tailor = cv_tailoring.tailor_in_background
        later.add_task(tailor, s.engine, s.data_dir, watch.runner, application_id, tailoring)
    return started


class CopilotStart(copilot.CopilotRequest):
    """The click; code_fill: the extension reads the tab, and its first read decides whether the
    form_reader runs (applai.apply.code_fill), so the start runs none."""

    code_fill: bool = False


@router.post("/browser/copilot", status_code=202)
def copilot_start(
    body: CopilotStart,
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


def _copilot_start(body: CopilotStart, session: Session, min_score: int,
                   request: Request, later: BackgroundTasks) -> copilot.Started:  # fmt: skip
    """The click's start, under copilot.CLICKS.

    A new application's form is captured as after a decision: its form's URL is looked for,
    then the form_reader agent reads it in the candidate's tab. One taken over below filled whose
    form_reader or Drafting failed is read or drafted again, as the retry routes do: 409 while
    that agent runs on it. CV tailoring starts here, first, on one not drafted yet or whose last
    tailoring failed; skipped while it runs (applai.pipeline.cv_tailoring). Refused in the demo,
    and to any page but the extension's. With code_fill, no form_reader starts here: the
    extension's first read decides.
    """
    s = request.app.state
    if s.demo:
        raise HTTPException(403, "Refused: copilot fills nothing in the demo.")
    watch: Watch | None = s.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    statuses, now = notion.applied_statuses(s.data_dir), utc(s.clock())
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
        # As a retry: a fresh hook state, in the candidate's tab.
        if s.address is not None or body.code_fill:
            application.form_agent_error = application.form_agent_reason = None
            if application.fill_error in (LOCK_FAILED, TAB_LEFT):
                application.fill_error = application.fill_failed_at = None
        if s.address is not None and not body.code_fill:
            _start_reader(started.application_id, session, request, later, in_kept_tab=False)
    elif application.state == ApplicationState.FORM_CAPTURED and application.draft_error:
        _start_drafting(application, session, request, later)
    elif application.state == ApplicationState.ANSWERS_CHECKED and application.fill_error:
        try:
            with watch.runner.lock(FORM_FILLER, application_id=application.id):
                application.fill_error = application.fill_failed_at = None
                application.fill_plan = application.fill_fields = None
                application.code_fill_reports = None  # the new plan is not code's first fill
                application.copilot_by_hand_at = application.copilot_send_unconfirmed_at = None
                application.copilot_send_note = None
                session.commit()
        except AlreadyRunning:
            raise HTTPException(409, f"Application {application.id} is being filled.") from None
        replan = True
    passed = application.state == ApplicationState.DRAFTED and copilot.pass_answers_gate(
        session, application
    )  # taken over at its answers gate: the click passes it
    tailoring = cv_tailoring.lock_at_click(watch.runner, application)
    try:
        session.commit()
    except BaseException:  # nothing written, and no background task releases the lock
        if tailoring is not None:
            tailoring.release()
        raise
    if tailoring is not None:  # first: Drafting, which a task above may start, waits for it
        tailor = cv_tailoring.tailor_in_background
        args = (s.engine, s.data_dir, watch.runner, started.application_id, tailoring)
        later.tasks.insert(0, BackgroundTask(tailor, *args))
    if passed or replan:
        later.add_task(s.plan_fill, s.engine, s.data_dir, watch.runner, started.application_id,
                       s.clock)  # fmt: skip
    if created:
        later.add_task(find_form, s.engine, started.application_id, watch.http)
        # Once found, or not, the form_reader reads it (ADR 0013).
        if s.address is not None and not body.code_fill:
            later.add_task(form_reader.read_in_chrome, s.engine, s.data_dir, watch.runner,
                           started.application_id, s.address, s.clock,
                           draft_in_background)  # fmt: skip
    return started


@router.post("/browser/copilot/preview")
def copilot_preview(
    body: copilot.PageRequest, session: _Session, request: Request
) -> copilot.Preview:
    """What the extension's click on the page would do, before it: the offer and application it
    takes, the page's language, the CV's languages and the refusal it would answer. Creates
    nothing."""
    s = request.app.state
    statuses, now = notion.applied_statuses(s.data_dir), utc(s.clock())
    try:
        return copilot.preview(session, LOCAL_USER_ID, body, s.data_dir, statuses, now)
    except (ProfileError, QuotaError) as error:  # their messages quote no value
        raise HTTPException(500, str(error)) from None


class OfferRead(BaseModel):
    title: str
    company: str


@router.post("/browser/copilot/read-offer")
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


class CopilotStatus(copilot.Status):
    """copilot's status, with the rows code filled that no option of the site holds (#1128)."""

    missing: list[Missing]


@router.get("/browser/copilot")
def copilot_status(
    url: str, session: _Session, request: Request,
    company: str | None = None, title: str | None = None,
) -> CopilotStatus:  # fmt: skip
    """Where the application of the offer at url, else of this company and title, stands, the
    files its fill plan attaches, each with the URL that serves it, and the rows the site lacks
    (missing_rows); 404 when the offer has no application."""
    data_dir = request.app.state.data_dir
    try:
        status = copilot.status(session, LOCAL_USER_ID, url, data_dir, company, title)
        missing = missing_rows(session.get_one(Application, status.application_id))
        return CopilotStatus(**dict(status), missing=missing)
    except copilot.Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None
    except (ProfileError, CvError) as error:  # their messages quote no value
        raise HTTPException(500, str(error)) from None


@router.get("/browser/copilot/{application_id}/infos")
def copilot_info_rows(
    application_id: int, session: _Session, request: Request
) -> list[copilot_infos.Info]:
    """What the candidate may copy into a field code could not fill, read from the profile
    (applai.apply.copilot_infos); 404 for an unknown application or another user's."""
    try:
        return copilot_infos.infos(
            session, LOCAL_USER_ID, application_id, request.app.state.data_dir
        )
    except copilot.Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None
    except ProfileError as error:  # its message quotes no value
        raise HTTPException(500, str(error)) from None


def _run_copilot[T](session: Session, fn: Callable[..., T], *args: Any, **kw: Any) -> T:
    try:
        with session.begin():
            return fn(session, LOCAL_USER_ID, *args, **kw)
    except copilot.Refused as refused:
        raise HTTPException(refused.status, str(refused)) from None
    except TransitionError as error:
        raise HTTPException(409, str(error)) from None


@router.post("/browser/copilot/{application_id}/fields", status_code=204)
def copilot_fields(application_id: int, body: browser.FieldsRead, session: _Session) -> None:
    """Store one page's fields read before « Suivant » or send on a copilot application."""
    shown = [f.model_dump() for f in body.fields]
    _run_copilot(session, copilot.save_fields, application_id, shown)


@router.post("/browser/copilot/{application_id}/saved", status_code=204)
def copilot_saved(application_id: int, body: browser.FieldsRead, session: _Session) -> None:
    """Keep the values the extension read in the candidate's tab, for « Réessayer »."""
    shown = [f.model_dump() for f in body.fields]
    _run_copilot(session, copilot.save_edits, application_id, shown)


@router.post("/browser/copilot/{application_id}/sent", status_code=204)
@router.post("/browser/copilot/{application_id}/sent-by-hand", status_code=204)
def copilot_sent(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks,
    body: browser.CopilotSend | None = None,
) -> None:  # fmt: skip
    """Record a copilot send (confirmed or « Je l'ai envoyée »), corrections and Notion."""
    fields, read_error = (body.fields, body.read_error) if body is not None else (None, False)
    if _run_copilot(session, copilot.record_sent, application_id, fields, read_error=read_error):
        s = request.app.state
        later.add_task(validation.write_sent_in_background, s.engine, s.data_dir, application_id)


@router.post("/browser/copilot/{application_id}/unconfirmed", status_code=204)
def copilot_unconfirmed(
    application_id: int, session: _Session, request: Request,
    body: browser.CopilotSend | None = None,
) -> None:  # fmt: skip
    """Record an unconfirmed send click on a copilot application; keeps state."""
    fields, read_error = (body.fields, body.read_error) if body is not None else (None, False)
    now = utc(request.app.state.clock())
    _run_copilot(
        session, copilot.mark_unconfirmed, application_id, now, fields, read_error=read_error
    )


@router.post("/browser/copilot/{application_id}/by-hand", status_code=204)
def copilot_by_hand(application_id: int, session: _Session, request: Request) -> None:
    """Record « Je finis à la main » after a fill failure, when no form_filler run is active."""
    watch: Watch | None = request.app.state.watch
    now = utc(request.app.state.clock())
    try:
        runner = watch.runner if watch is not None else None
        lock = runner.lock(FORM_FILLER, application_id=application_id) if runner else nullcontext()
    except AlreadyRunning:
        raise HTTPException(409, f"Application {application_id} is being filled.") from None
    with lock:
        _run_copilot(session, copilot.finish_by_hand, application_id, now)


@router.post("/applications/{application_id}/cv/headline/keep", status_code=204)
def keep_cv_headline(application_id: int, request: Request) -> None:
    """« Garder » in the side panel: the CV's title line accepted, one label, once."""
    s = request.app.state
    try:
        cv_headline.keep(
            s.watch.runner if s.watch else None, s.engine, LOCAL_USER_ID, application_id
        )
    except correct.NotFound:
        raise HTTPException(404, "no such application") from None
    except correct.GateRefused as error:
        raise HTTPException(409, str(error)) from None


@router.post("/applications/{application_id}/cv/intro")
def edit_cv_intro(
    application_id: int,
    body: cv_headline.IntroRequest,
    session: _Session,
    profile: _Profile,
    request: Request,
) -> correct.Draft:
    """The candidate's own intro on copilot (applai.form.cv_headline): the draft. 409 when it
    is refused, empty or taking the CV over one page among them, or a render fails."""
    s, edit = request.app.state, cv_headline.Edit(LOCAL_USER_ID, application_id, body.text)
    try:
        runner = s.watch.runner if s.watch else None
        cv_headline.edit_intro(runner, s.engine, s.data_dir, profile, edit)
    except correct.NotFound:
        raise HTTPException(404, "no such application") from None
    except correct.GateRefused as error:
        raise HTTPException(409, str(error)) from None
    with session.begin():
        return correct.draft(session, LOCAL_USER_ID, application_id, profile)


@router.post("/applications/{application_id}/generate")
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


@router.delete("/applications/{application_id}/fast-apply", status_code=204)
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


@router.post("/applications/{application_id}/check")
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


@router.get("/applications/{application_id}/cv")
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
