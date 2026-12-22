"""The routes of texts: reading the form, drafting, correcting, the CV and writing rules."""

# The helpers the modules share keep their underscore, as in app.py before the split.
# pyright: reportPrivateUsage=false

from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from applai.agents import AgentError, AlreadyRunning, locked_subject
from applai.api.deps import _for_agents, _Profile, _Session
from applai.apply import code_fill, copilot
from applai.form import cv_headline
from applai.models import LOCAL_USER_ID, Application, DraftAnswer
from applai.orchestrator import ApplicationState, TransitionError
from applai.pipeline.drafting import draft_in_background
from applai.texts import correct, form_reader, variants
from applai.texts.capture import landed
from applai.texts.cv import Lang
from applai.texts.cv_generate import Contract, TitleRefused, generate_cv
from applai.texts.cv_tailoring import AGENT as CV_TAILORING
from applai.texts.draft.agent import AGENT as DRAFTING
from applai.texts.draft.answer import COVER_LETTER
from applai.texts.draft.checks import DraftingError
from applai.texts.drafting import redraft_answer, redraft_short_letter
from applai.texts.gate import cv as gate_cv
from applai.texts.gate import rewrite as gate_rewrite
from applai.texts.gate import writing_rules as rules
from applai.texts.gate.decision import AnswerDecision, AnswerRequest, GateRefused, NotFound
from applai.texts.pdf.cv_source import CvError
from applai.watch.scan import Watch

router = APIRouter(prefix="/api")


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


@router.put("/applications/{application_id}/form-url")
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


@router.post("/applications/{application_id}/retry-capture", status_code=202)
def retry_capture(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Run the form_reader agent again, in the background, on an application it failed to read
    (applai.texts.form_reader), with a fresh hook state: it opens a new tab and reads again. Nothing
    is filled, and only this route, capture_in_kept_tab and a paste run the agent again.

    Refused while the agent runs on it: its lock is taken here and released by the background
    task, however it ends."""
    _read_form_again(application_id, session, request, later, in_kept_tab=False)


@router.post("/applications/{application_id}/resume-capture", status_code=202)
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
                   application_id, s.address, s.clock, draft_in_background, lock,
                   in_kept_tab)  # fmt: skip


@router.post("/applications/{application_id}/draft", status_code=202)
def draft(application_id: int, session: _Session, request: Request, later: BackgroundTasks) -> None:
    """Draft a form_captured application again, after a failure, in the background. Refused
    while Drafting runs on it: its lock is taken here and released by the background task,
    however it ends."""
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


@router.post("/applications/{application_id}/draft/{answer_id}")
def decide_answer(
    application_id: int,
    answer_id: int,
    body: AnswerRequest,
    session: _Session,
    profile: _Profile,
    request: Request,
) -> correct.Answer:
    """Accept, edit or reject an answer, recorded as a label (applai.texts.correct).

    A rejected answer is then drafted again with the reason, while the candidate waits; if
    that fails (502) it stays rejected, and the candidate rejects or edits it again.
    """
    rejects = body.decision == AnswerDecision.REJECT
    watch: Watch | None = request.app.state.watch
    if rejects and watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    try:
        with session.begin():
            answer = correct.decide(session, LOCAL_USER_ID, application_id, answer_id, body)
            decided = correct.answer_view(answer, profile)
    except NotFound:
        raise HTTPException(404, "no such answer") from None
    except GateRefused as error:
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


@router.post("/applications/{application_id}/draft/{answer_id}/short")
def short_cover_letter(
    application_id: int,
    answer_id: int,
    session: _Session,
    profile: _Profile,
    request: Request,
) -> correct.Answer:
    """Draft a cover letter again in 150 to 200 words, while the candidate waits. Refuses
    non-cover-letter answers and applications not in drafted (409). On Drafting failure (502),
    including a letter over 200 words or its field's max_chars, the earlier letter stays
    unchanged."""
    watch = _watch(request)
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
    except GateRefused as error:
        raise HTTPException(409, str(error)) from None
    try:
        updated = redraft_short_letter(watch.runner, request.app.state.engine, answer_id, profile)
    except (AgentError, DraftingError) as error:  # these messages hold no candidate data
        raise HTTPException(502, str(error)) from None
    return correct.answer_view(updated, profile)


@router.post("/applications/{application_id}/draft/{answer_id}/formal")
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
    except NotFound:
        raise HTTPException(404, "no such answer") from None
    except GateRefused as error:
        raise HTTPException(409, str(error)) from None


@router.post("/applications/{application_id}/rewrite")
def rewrite_answers(
    application_id: int,
    body: gate_rewrite.RewriteRequest,
    profile: _Profile,
    request: Request,
) -> correct.Draft:
    """Draft again the texts that got remarks (or every text with an instruction alone), or a
    remark's passage alone; on copilot past drafted, the page gets it (code_fill.refill)."""
    watch, engine = _watch(request), request.app.state.engine
    try:
        return gate_rewrite.rewrite(
            watch.runner, engine, LOCAL_USER_ID, application_id, body, profile, code_fill.refill
        )
    except NotFound:
        raise HTTPException(404, "no such application or answer") from None
    except (GateRefused, AlreadyRunning) as error:
        raise HTTPException(409, str(error)) from None
    except gate_rewrite.InvalidPassage as error:
        raise HTTPException(422, str(error)) from None
    except (AgentError, DraftingError) as error:  # these messages hold no candidate data
        raise HTTPException(502, str(error)) from None


@router.post("/applications/{application_id}/answers/{answer_id}/variants")
def ask_variants(
    application_id: int,
    answer_id: int,
    profile: _Profile,
    request: Request,
    body: variants.VariantsRequest | None = None,
) -> list[variants.Variant]:
    """Draft three versions of an answer to pick from (applai.texts.variants): those kept."""
    runner, on = _watch(request).runner, variants.On(LOCAL_USER_ID, application_id, answer_id)
    asked, engine = body or variants.VariantsRequest(), request.app.state.engine
    try:
        return variants.ask(runner, engine, on, asked, profile)
    except NotFound:
        raise HTTPException(404, "no such application or answer") from None
    except (GateRefused, AlreadyRunning) as error:
        raise HTTPException(409, str(error)) from None
    except (AgentError, DraftingError) as error:  # these messages hold no candidate data
        raise HTTPException(502, str(error)) from None


@router.post("/applications/{application_id}/answers/{answer_id}/variants/{n}")
def pick_variant(
    application_id: int,
    answer_id: int,
    n: int,
    session: _Session,
    profile: _Profile,
    request: Request,
) -> correct.Draft:
    """Make an answer's variant n, from 0, its text; on copilot past drafted, the page gets it."""
    runner, on = _watch(request).runner, variants.On(LOCAL_USER_ID, application_id, answer_id, n)
    try:
        variants.pick(runner, request.app.state.engine, on, code_fill.refill, profile)
    except NotFound:
        raise HTTPException(404, "no such application or answer") from None
    except (GateRefused, AlreadyRunning, DraftingError) as error:
        raise HTTPException(409, str(error)) from None
    with session.begin():
        return correct.draft(session, LOCAL_USER_ID, application_id, profile)


def _watch(request: Request) -> Watch:
    watch: Watch | None = request.app.state.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    return watch


@router.post("/applications/{application_id}/cv/changes/{change_id}")
def decide_cv_change(
    application_id: int,
    change_id: int,
    body: AnswerRequest,
    session: _Session,
    profile: _Profile,
) -> gate_cv.CvChangeView:
    """Accept, edit (a reword) or reject a CV change, recorded as a label (applai.texts.correct)."""
    try:
        with session.begin():
            change = gate_cv.decide_cv_change(
                session, LOCAL_USER_ID, application_id, change_id, body
            )
            return gate_cv.cv_change_view(change, profile)
    except NotFound:
        raise HTTPException(404, "no such change") from None
    except GateRefused as error:
        raise HTTPException(409, str(error)) from None


@router.post("/applications/{application_id}/cv/headline")
def edit_cv_headline(
    application_id: int, body: gate_cv.HeadlineRequest, session: _Session, profile: _Profile,
    request: Request,
) -> correct.Draft:  # fmt: skip
    """Replace the CV's title line with the candidate's (applai.form.cv_headline): the draft. 409
    when a rule refuses it, its title line on two lines of the CV among them, or a render fails."""
    s, edit = request.app.state, cv_headline.Edit(LOCAL_USER_ID, application_id, body)
    try:
        cv_headline.edit(s.watch.runner if s.watch else None, s.engine, s.data_dir, profile, edit)
    except NotFound:
        raise HTTPException(404, "no such application") from None
    except GateRefused as error:
        raise HTTPException(409, str(error)) from None
    with session.begin():
        return correct.draft(session, LOCAL_USER_ID, application_id, profile)


@router.post("/applications/{application_id}/cv/photo")
def switch_cv_photo(
    application_id: int, body: gate_cv.PhotoRequest, session: _Session, profile: _Profile
) -> correct.Draft:
    """Switch the CV's photo between with and without (applai.texts.correct): the draft."""
    try:
        with session.begin():
            gate_cv.switch_cv_photo(session, LOCAL_USER_ID, application_id, body)
            return correct.draft(session, LOCAL_USER_ID, application_id, profile)
    except NotFound:
        raise HTTPException(404, "no such application") from None
    except GateRefused as error:
        raise HTTPException(409, str(error)) from None


@router.post("/applications/{application_id}/answers-checked", status_code=204)
def answers_checked(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Close the answers gate: 409 until every answer is accepted or edited. The fill is
    then planned in the background with the watch's runner (applai.form.filling), and in the demo
    its recorded fill replayed (applai.demo.demo_fill)."""
    watch: Watch | None = request.app.state.watch
    try:  # refused while Drafting or CV tailoring runs: a closed gate would drop a CV tailored
        lock = watch.runner.lock(DRAFTING, application_id=application_id) if watch else None
    except AlreadyRunning:
        raise HTTPException(409, f"Application {application_id} is being drafted.") from None
    try:  # reopen takes it before it moves the application to drafted: checking it is enough
        if watch and watch.runner.held(CV_TAILORING, locked_subject(application_id=application_id)):
            raise HTTPException(409, f"Application {application_id}'s CV is being tailored.")
        with session.begin():
            correct.check_answers(session, LOCAL_USER_ID, application_id)
    except NotFound:
        raise HTTPException(404, "no such application") from None
    except (GateRefused, TransitionError) as error:
        raise HTTPException(409, str(error)) from None
    finally:
        if lock:
            lock.release()
    if watch is not None:
        s = request.app.state
        later.add_task(s.plan_fill, s.engine, s.data_dir, watch.runner, application_id, s.clock)


@router.get("/cv")
def generated_cv(
    title: str, contract: Contract, lang: Lang, photo: bool, profile: _Profile, request: Request
) -> Response:
    """A CV for this title, contract, language, photo (applai.texts.cv_generate), stored nowhere."""
    try:
        pdf, name = generate_cv(request.app.state.data_dir, profile, title, contract, lang, photo)
    except TitleRefused as error:
        raise HTTPException(422, str(error)) from None
    except CvError as error:  # its message holds no value of the CV source
        raise HTTPException(500, str(error)) from None
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})  # fmt: skip


@router.get("/writing-rules")
def list_writing_rules(session: _Session) -> list[rules.WritingRuleView]:
    """The candidate's writing rules, newest first."""
    return rules.writing_rules(session, LOCAL_USER_ID)


@router.post("/writing-rules", status_code=201)
def create_writing_rule(body: rules.WritingRuleUpdate, session: _Session) -> rules.WritingRuleView:
    """Add a general writing rule, one tied to no application."""
    with session.begin():
        return rules.add_writing_rule(session, LOCAL_USER_ID, body)


@router.patch("/writing-rules/{rule_id}")
def update_writing_rule(
    rule_id: int, body: rules.WritingRuleUpdate, session: _Session
) -> rules.WritingRuleView:
    """Edit the text of one writing rule of the candidate."""
    try:
        with session.begin():
            return rules.edit_writing_rule(session, LOCAL_USER_ID, rule_id, body)
    except NotFound:
        raise HTTPException(404, "no such writing rule") from None


@router.delete("/writing-rules/{rule_id}", status_code=204)
def remove_writing_rule(rule_id: int, session: _Session) -> None:
    """Delete one writing rule of the candidate."""
    try:
        with session.begin():
            rules.delete_writing_rule(session, LOCAL_USER_ID, rule_id)
    except NotFound:
        raise HTTPException(404, "no such writing rule") from None
