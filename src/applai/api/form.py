"""The routes of the form: filling, Review, the gates up to the send, drop and rescue, and a
question the candidate points at in it on copilot."""

# The helpers the modules share keep their underscore, as in app.py before the split.
# pyright: reportPrivateUsage=false

import mimetypes
from collections.abc import Callable
from typing import Any, cast

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy import CursorResult, true, update
from sqlalchemy.orm import Session

from applai.agents import AgentError, AlreadyRunning, locked_subject
from applai.api.deps import _for_agents, _Profile, _Session, _watch
from applai.api.panel_route import PanelRoute
from applai.apply import by_hand, by_hand_check, copilot, copilot_question
from applai.form import choice_answers, street_answers, validation
from applai.form.fill_files import CV, LETTER_PREFIX, Slot, file_path, letter_language
from applai.form.fill_queue import FORM_FILLER
from applai.form.review import screen
from applai.form.sent import sent_file
from applai.models import FILL_AGAIN, LOCAL_USER_ID, Application, Offer, forget_fill, stop
from applai.models.base import utc
from applai.offers import company_contact, duplicates
from applai.orchestrator import FILL_AGAIN_STATES, Actor, ApplicationState, TransitionError, move
from applai.pipeline.drafting import draft_in_background
from applai.profile import ProfileError, load_profile
from applai.run_lock import RunLock
from applai.texts import correct, form_reader
from applai.texts.cv import cv_name
from applai.texts.cv_tailoring import AGENT as CV_TAILORING
from applai.texts.cv_tailoring_again import tailor_again
from applai.texts.draft.agent import AGENT as DRAFTING
from applai.texts.draft.answer import COVER_LETTER
from applai.texts.draft.checks import DraftingError
from applai.texts.gate.decision import NotFound
from applai.watch.scan import Watch

router = APIRouter(prefix="/api")
panel = APIRouter(route_class=PanelRoute)  # the side panel words its refusals


@panel.post("/applications/{application_id}/questions")
def ask_question(
    application_id: int, body: copilot_question.Question, profile: _Profile, request: Request
) -> correct.Draft:
    """Draft the answer to a question the candidate points at on copilot, for its box
    (applai.apply.copilot_question): the draft. 409 when it takes none now or Drafting runs on
    it, 422 for a box that is no text field of the page, 502, kept as its draft_error."""
    runner, engine = _watch(request).runner, request.app.state.engine
    try:
        copilot_question.ask(runner, engine, application_id, body, profile)
    except NotFound:
        raise HTTPException(404, "no such application") from None
    except (copilot_question.Refused, AlreadyRunning) as error:
        raise HTTPException(409, str(error)) from error
    except copilot_question.BadField as error:
        raise HTTPException(422, str(error)) from error
    except (AgentError, DraftingError) as error:  # these messages hold no candidate data
        raise HTTPException(502, str(error)) from error
    with Session(engine) as session:
        return correct.draft(session, LOCAL_USER_ID, application_id, profile)


router.include_router(panel)


@router.post("/applications/{application_id}/fill", status_code=202)
def plan_again(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Plan an answers_checked application's fill again, after a failure, in the background;
    the form_filler agent fills it at the extension's next ask (applai.form.form_filler)."""
    application = _for_agents(session, application_id)
    if application.state != ApplicationState.ANSWERS_CHECKED:
        raise HTTPException(409, f"Application {application_id} is not waiting for Filling.")
    if application.copilot_tab_closed:
        raise HTTPException(409, copilot.TAB_CLOSED)
    watch: Watch | None = request.app.state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    application.fill_error = application.fill_failed_at = None
    application.code_fill_reports = None  # the new plan is not code's first fill
    application.form_url_error = application.form_failed_page = None  # a page read before the gate
    application.copilot_by_hand_at = application.copilot_send_unconfirmed_at = None
    application.copilot_send_note = None
    session.commit()
    s = request.app.state
    later.add_task(s.plan_fill, s.engine, s.data_dir, watch.runner, application_id, s.clock)


@router.post("/applications/{application_id}/fill-again", status_code=204)
def fill_again(application_id: int, session: _Session, request: Request) -> None:
    """Ask the form_filler agent to fill a form filled once again, in a new tab, with the same
    plan (applai.form.form_filler); the state stays, a send authorization is cleared (ADR 0003)
    with the last send's error, and fast apply ends: the candidate may have edited the tab (ADR
    0012)."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    in_chrome = application.read_in_chrome_at is not None  # LinkedIn's has no form URL
    if (
        application.state not in FILL_AGAIN_STATES
        or application.fill_plan is None
        or (application.form_url is None and not in_chrome)
    ):
        raise HTTPException(409, f"Application {application_id} has no filled form to fill again.")
    if application.copilot_tab_closed:
        raise HTTPException(409, copilot.TAB_CLOSED)
    application.fill_again_at = utc(request.app.state.clock())
    application.fill_error = application.send_error = application.send_authorized_at = None
    stop(application, FILL_AGAIN)
    session.commit()


@router.post("/applications/{application_id}/reopen-answers", status_code=204)
def reopen_answers(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Send an application past the answers gate, below validated, back to drafted: its answers
    and CV changes keep their text and decision, its fill and review are forgotten, planned
    again at the next gate, and its send authorization and fast apply end (ADR 0003, 0012).
    One without a CV tailoring (dropped at render, or failed) is tailored again in the
    background under CV tailoring's lock, taken here (applai.texts.cv_tailoring_again).
    409 in any other state, while its CV is tailored, or once another session moved it."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    watch: Watch | None = request.app.state.watch
    lock: RunLock | None = None
    if watch is not None and application.cv_photo is None:
        try:
            lock = watch.runner.lock(CV_TAILORING, application_id=application_id)
        except AlreadyRunning:
            raise HTTPException(
                409, f"Application {application_id}'s CV is being tailored."
            ) from None
    try:
        move(session, application, ApplicationState.DRAFTED, Actor.CANDIDATE)
        forget_fill(application)
        session.commit()
    except BaseException as error:  # nothing written, and no background task releases the lock
        if lock is not None:
            lock.release()
        if isinstance(error, TransitionError):
            raise HTTPException(409, str(error)) from None
        raise
    if watch is not None and lock is not None:
        s = request.app.state
        later.add_task(tailor_again, s.engine, s.data_dir, watch.runner, application_id, lock)


@router.post("/applications/{application_id}/read-again", status_code=202)
def read_again(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Have the form_reader agent read the form again, in the background, of an application
    drafted to reviewed (applai.texts.form_reader): it changes only once the read succeeds.
    409 in any other state, on copilot, by hand, or while an agent works on it: the
    form_reader's lock is taken first, as fill_next then starts no fill, and the background
    task releases it."""
    application = _for_agents(session, application_id)
    if not form_reader.to_read_again(application):
        raise HTTPException(409, f"Application {application_id}'s form cannot be read again.")
    s, runner = request.app.state, _watch(request).runner
    if s.address is None:
        raise HTTPException(503, "applAI has no address for the agent: it was started without it.")
    busy = HTTPException(409, f"An agent works on application {application_id}.")
    try:
        lock = runner.lock(form_reader.AGENT, application_id=application_id)
    except AlreadyRunning:
        raise busy from None
    try:
        # The check for a company contact, on fast apply: the Review it precedes may send.
        others = (DRAFTING, CV_TAILORING, FORM_FILLER, company_contact.AGENT)
        if application_id in runner.running() or any(runner.held(a, lock.on) for a in others):
            raise busy
        application.form_agent_error = application.form_agent_reason = None
        session.commit()
    except BaseException:  # no background task will release the lock
        lock.release()
        raise
    args = (s.engine, s.data_dir, runner, application_id, s.address, s.clock, draft_in_background)
    later.add_task(form_reader.read_in_chrome, *args, lock, tabs=s.reader_tabs)


class DraftRead(correct.Draft):
    cv_tailoring: bool  # CV tailoring holds its run lock on the application


@router.get("/applications/{application_id}/draft")
def read_draft(
    application_id: int, session: _Session, profile: _Profile, request: Request
) -> DraftRead:
    """The answers drafted for an application, each with the facts its sentences cite, and
    whether its CV is being tailored."""
    watch: Watch | None = request.app.state.watch
    subject = locked_subject(application_id=application_id)
    # Before the draft: a run stores its result before it releases its lock.
    tailoring = watch is not None and watch.runner.held(CV_TAILORING, subject) > 0
    try:
        view = correct.draft(session, LOCAL_USER_ID, application_id, profile)
    except NotFound:
        raise HTTPException(404, "no such application") from None
    return DraftRead(**dict(view), cv_tailoring=tailoring)


@router.get("/applications/{application_id}/review")
def read_review(application_id: int, session: _Session, request: Request) -> screen.FormReview:
    """Filled fields and Review problems for an application."""
    try:
        return screen.read_review(
            session, LOCAL_USER_ID, application_id, request.app.state.data_dir
        )
    except screen.NotFound:
        raise HTTPException(404, "no such application") from None


@router.post("/applications/{application_id}/choices/{field}", status_code=204)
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


@router.post("/applications/{application_id}/street", status_code=204)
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


@router.post("/applications/{application_id}/review", status_code=202)
@router.post("/browser/copilot/{application_id}/review", status_code=202)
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
    later.add_task(s.review, s.engine, s.data_dir, watch.runner, application_id, s.clock)


@router.get("/applications/{application_id}/screenshot")
def application_screenshot(
    application_id: int, session: _Session, request: Request
) -> FileResponse:
    """Serve the stored screenshot of a filled form, or 404 when absent: a PNG, or the JPEG the
    form_filler agent took (applai.form.form_filler)."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    path = screen.screenshot_path(request.app.state.data_dir, application_id)
    if path is None:
        raise HTTPException(404, "no screenshot")
    with path.open("rb") as image:
        jpeg = image.read(3) == b"\xff\xd8\xff"
    return FileResponse(path, media_type="image/jpeg" if jpeg else "image/png")


@router.get("/applications/{application_id}/files/{slot}")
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
        if slot != CV:  # the CV is shown even when the site keeps its own (copilot_status)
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


@router.post("/applications/{application_id}/form-checked", status_code=204)
def form_checked(
    application_id: int,
    session: _Session,
    body: validation.FormCheckedRequest | None = None,
) -> None:
    """Record the candidate's form check as a label and move reviewed -> form_checked."""
    req = body or validation.FormCheckedRequest()
    _run_gate(session, lambda: validation.check_form(session, LOCAL_USER_ID, application_id, req))


@router.post("/applications/{application_id}/validate", status_code=204)
def validate_application(application_id: int, session: _Session) -> None:
    """Record final validation as a label and move form_checked -> validated."""
    _run_gate(
        session, lambda: validation.validate_application(session, LOCAL_USER_ID, application_id)
    )


@router.post("/applications/{application_id}/authorize-send", status_code=204)
def authorize_send(application_id: int, session: _Session, request: Request) -> None:
    """Record send authorization for one validated application (ADR 0003)."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if application.state != ApplicationState.VALIDATED:
        raise HTTPException(409, f"Application {application_id} is not validated.")
    if application.fill_again_at is not None:  # authorized on the new tab, once it is filled
        raise HTTPException(409, f"Application {application_id} is being filled again.")
    application.send_authorized_at = utc(request.app.state.clock())
    application.send_error = None
    session.commit()


@router.post("/applications/{application_id}/validate-and-authorize", status_code=204)
def validate_and_authorize(
    application_id: int,
    session: _Session,
    request: Request,
    body: validation.ValidateAndAuthorizeRequest,
) -> None:
    """« Tout est bon, envoyer »: form check, final validation and send authorization, those
    still missing, in one transaction (ADR 0003); a refusal's detail is a message code."""
    now = utc(request.app.state.clock())
    _run_gate(
        session,
        lambda: validation.validate_and_authorize(
            session, LOCAL_USER_ID, application_id, body, now
        ),
    )


@router.post("/applications/{application_id}/sent", status_code=204)
def mark_sent(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Record manual send as a label, move validated -> sent, and write back to Notion."""
    _run_gate(session, lambda: validation.mark_sent(session, LOCAL_USER_ID, application_id))
    s = request.app.state
    later.add_task(validation.write_sent_in_background, s.engine, s.data_dir, application_id)


@router.post("/applications/{application_id}/sent-outside", status_code=204)
def mark_sent_outside(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Record a send the candidate made outside applAI, from any non-terminal state, and write
    back to Notion. It sends nothing and gives the extension nothing to do (ADR 0003)."""
    _run_gate(session, lambda: validation.mark_sent_outside(session, LOCAL_USER_ID, application_id))
    s = request.app.state
    later.add_task(validation.write_sent_in_background, s.engine, s.data_dir, application_id)


@router.post("/applications/{application_id}/drop", status_code=204)
def drop_application(
    application_id: int,
    session: _Session,
    body: validation.DropRequest,
) -> None:
    """Drop a non-terminal application and record the candidate's reasons as a label."""
    _run_gate(
        session, lambda: validation.drop_application(session, LOCAL_USER_ID, application_id, body)
    )


@router.post("/applications/{application_id}/rescue", status_code=204)
def rescue_application(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """« Repêcher »: back to the stage before the drop, as the candidate; it sends nothing, and
    the application passes its gates again (ADR 0003). 409 unless dropped, and while another
    application, in progress or sent, has its form (applai.offers.duplicates), naming it. One
    back to created goes on by itself: its form is read as after the accept, or its tab opened."""

    def rescue() -> None:
        validation.rescue_application(session, LOCAL_USER_ID, application_id)
        duplicates.rescued(session, session.get_one(Application, application_id))

    try:
        _run_gate(session, rescue)
    except duplicates.DuplicateKept as kept:
        raise HTTPException(409, kept.detail) from None
    _read_in_chrome(request, later, application_id)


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
