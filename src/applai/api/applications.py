"""The routes of the Applications dashboard: the board, a trace, a refusal, an interview, its
rounds, their prep sheets and debriefs, an exchange with the company, an archive."""

# The helpers the modules share keep their underscore, as in app.py before the split.
# pyright: reportPrivateUsage=false

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from applai import rounds, trace
from applai.agents import AlreadyRunning, locked_subject
from applai.api.deps import _company_logos, _Session, _watch
from applai.applications import ArchiveReason, Board, board
from applai.chrome.extension import open_tabs
from applai.control import supervisor
from applai.database import hold_write_lock
from applai.form import fill_queue
from applai.models import LOCAL_USER_ID, Application, InterviewRound, Label
from applai.models.base import utc
from applai.orchestrator import Actor, ApplicationState, move
from applai.pipeline import prep_sheet
from applai.texts import form_reader
from applai.training import debrief
from applai.watch import glassdoor, kept_replies, notion
from applai.watch.scan import Watch

router = APIRouter(prefix="/api")


def _preparing(request: Request) -> set[int]:
    """The rounds whose prep sheet is being prepared: asked before any round is read."""
    watch: Watch | None = request.app.state.watch
    return prep_sheet.preparing(watch.runner) if watch else set()


@router.get("/applications")
def applications(session: _Session, request: Request) -> Board:
    """The candidate's applications: in progress, waiting, interviews, exchanges, sent,
    refused, dropped, archived."""
    watch: Watch | None = request.app.state.watch
    running = watch.runner.running() if watch else {}
    preparing = _preparing(request)
    blocked = supervisor.blocked(session, LOCAL_USER_ID)
    waits = fill_queue.waits(session, request.app.state.data_dir, running)
    statuses = notion.applied_statuses(request.app.state.data_dir)
    tabs = open_tabs(request)
    found = board(session, LOCAL_USER_ID, tabs, running, blocked, waits, statuses)
    rows = [*found.in_progress, *found.waiting, *found.sent, *found.refused, *found.dropped]
    rows += [*found.interviews, *found.exchanges, *found.archived]
    rated = glassdoor.ratings(session, LOCAL_USER_ID, [row.company for row in rows])
    stand = rounds.standings(session, LOCAL_USER_ID, utc(request.app.state.clock()))
    for row in rows:
        row.glassdoor = rated.get(row.company)
        if row.id in stand:
            where = stand[row.id]
            row.process, row.round_position, row.round_count, row.rounds, row.answer_late = where
            for round in row.rounds:
                round.preparing = round.id in preparing
        # A read asked for holds its lock before its run starts: the card says so at once.
        if watch and row.id is not None and row.running is None:
            on = locked_subject(application_id=row.id)
            row.running = form_reader.AGENT if watch.runner.held(form_reader.AGENT, on) else None
    _company_logos(request, rows)
    return found


@router.get("/applications/{application_id}/trace")
def application_trace(application_id: int, request: Request) -> trace.ApplicationTrace:
    """The timeline of an application: its agent runs and the candidate's gates, in order."""
    try:
        return trace.application_trace(request.app.state.engine, LOCAL_USER_ID, application_id)
    except trace.NotFound:
        raise HTTPException(404, "no such application") from None


def _known(session: Session, application_id: int) -> Application:
    """The candidate's application; 404 when unknown."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    return application


def _locked(session: Session, application_id: int) -> Application:
    """The candidate's application, read under the write lock; 404 when unknown."""
    hold_write_lock(session)
    return _known(session, application_id)


def _sent(session: Session, application_id: int) -> Application:
    """The same, sent, archived or not; 409 when it is not."""
    application = _locked(session, application_id)
    if application.state != ApplicationState.SENT:
        raise HTTPException(409, f"Application {application_id} is {application.state}.")
    return application


def _locked_sent(session: Session, application_id: int) -> Application:
    """The same, and not archived: 409 application_archived, which the page words."""
    application = _sent(session, application_id)
    if application.archived_at is not None:
        raise HTTPException(409, "application_archived")
    return application


def _answered(
    session: Session, request: Request, later: BackgroundTasks, application_id: int, undo: bool
) -> None:
    """Move a sent application to refused, or a refused one back (undo), and nothing else, under
    the write lock so two clicks land one after the other (the second: 409); then Notion follows
    in the background."""
    sent, refused = ApplicationState.SENT, ApplicationState.REFUSED
    start, to = (refused, sent) if undo else (sent, refused)
    with session.begin():
        application = _locked(session, application_id)
        if application.state != start:  # refused -> sent only: any state -> sent is a send
            raise HTTPException(409, f"Application {application_id} is {application.state}.")
        if not undo and application.refusal_quote is not None:  # confirmed: its reply is seen
            kept_replies.refused(session, application_id, utc(request.app.state.clock()))
        if undo:  # not a refusal, says the candidate: no longer shown as one, sure or probable
            application.refusal_quote = application.refusal_received_at = None
            kept_replies.forget(session, application_id, "refusal", "probable_refusal")
        move(session, application, to, Actor.CANDIDATE)
    s = request.app.state
    later.add_task(notion.write_progress_in_background, s.engine, s.data_dir, application_id)


@router.post("/applications/{application_id}/refusal", status_code=204)
def refuse(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Record the company's no to a sent application: sent -> refused, and Notion follows."""
    _answered(session, request, later, application_id, undo=False)


@router.delete("/applications/{application_id}/refusal", status_code=204)
def undo_refusal(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Undo a refusal: refused -> sent, and Notion follows."""
    _answered(session, request, later, application_id, undo=True)


def _date(  # noqa: PLR0913 - what _answered takes, and the fact
    session: Session,
    request: Request,
    later: BackgroundTasks,
    application_id: int,
    fact: notion.Fact,
    undo: bool,
) -> None:
    """Date the fact, interview or exchange, of a sent application, or clear it (undo): no state
    moves; then Notion follows in the background."""
    column = f"{fact}_at"
    with session.begin():
        application = _locked_sent(session, application_id)
        if (getattr(application, column) is None) == undo:
            found = f"no {fact}" if undo else f"an {fact} already"
            raise HTTPException(409, f"Application {application_id} has {found} recorded.")
        if undo and fact == "interview":
            found = rounds.of(session, application_id)
            if not all(map(rounds.mailed_only, found)):
                raise HTTPException(409, f"Application {application_id} has an interview round.")
            for round in found:  # only mails wrote them: the undo takes them back
                session.delete(round)
        if undo:
            kept_replies.forget(session, application_id, fact)
        setattr(application, column, None if undo else utc(request.app.state.clock()))
    s = request.app.state
    later.add_task(notion.write_progress_in_background, s.engine, s.data_dir, application_id, fact)


@router.post("/applications/{application_id}/interview", status_code=204)
def record_interview(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Record that the company invited the candidate to an interview."""
    _date(session, request, later, application_id, "interview", undo=False)


@router.delete("/applications/{application_id}/interview", status_code=204)
def undo_interview(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Undo a recorded interview, and the rounds only mails wrote; 409 while the application has
    another round, which it would hide."""
    _date(session, request, later, application_id, "interview", undo=True)


@router.get("/applications/{application_id}/rounds")
def interview_rounds(
    application_id: int, session: _Session, request: Request
) -> list[rounds.Listed]:
    """The application's interview rounds, in order, whatever its state: a refusal keeps them."""
    preparing = _preparing(request)
    _known(session, application_id)
    found = rounds.listed(session, application_id)
    for round in found:
        round.preparing = round.id in preparing
    return found


def _prepare_sheet(
    request: Request, later: BackgroundTasks, application_id: int, round_id: int
) -> bool:
    """Prepare the round's sheet in the background, once the round is committed, under a lock the
    task releases. False, and nothing starts, while one is being prepared or without the watch."""
    s = request.app.state
    if s.watch is None:
        return False
    try:
        lock = prep_sheet.lock(s.watch.runner, application_id, round_id)
    except AlreadyRunning:  # that run's sheet stands
        return False
    task = prep_sheet.prepare_in_background
    later.add_task(task, s.engine, s.data_dir, s.watch.runner, round_id, lock)
    return True


@router.post("/applications/{application_id}/rounds", status_code=204)
def add_round(
    application_id: int,
    body: rounds.Written,
    session: _Session,
    request: Request,
    later: BackgroundTasks,
) -> None:
    """Add an interview round, the last one, to a sent application. The first interview applAI
    hears of is recorded with it, and Notion follows, as for record_interview. A planned round's
    prep sheet is prepared next."""
    s = request.app.state
    with session.begin():
        application = _locked_sent(session, application_id)
        first = application.interview_at is None
        if first:
            application.interview_at = utc(s.clock())
        round_id = rounds.add(session, application, body).id
    if first:
        later.add_task(
            notion.write_progress_in_background, s.engine, s.data_dir, application_id, "interview"
        )
    if body.status == "planned":
        _prepare_sheet(request, later, application_id, round_id)


def _locked_round(session: Session, application_id: int, round_id: int) -> InterviewRound:
    """The round of a sent application, read under the write lock; 404 when it is not one of its
    own."""
    _locked_sent(session, application_id)
    return _own_round(session, application_id, round_id)


def _own_round(session: Session, application_id: int, round_id: int) -> InterviewRound:
    round = session.get(InterviewRound, round_id)
    if round is None or round.application_id != application_id:
        raise HTTPException(404, "no such interview round")
    return round


@router.put("/applications/{application_id}/rounds/{round_id}", status_code=204)
def change_round(  # noqa: PLR0913 - the round, its values, and what starts its prep sheet
    application_id: int,
    round_id: int,
    body: rounds.Written,
    session: _Session,
    request: Request,
    later: BackgroundTasks,
) -> None:
    """Replace every value of an interview round: of two changes that overlap, the later stands.
    One planned again with no prep sheet yet gets it."""
    with session.begin():
        starts = rounds.write(_locked_round(session, application_id, round_id), body)
    if starts:
        _prepare_sheet(request, later, application_id, round_id)


@router.patch("/applications/{application_id}/rounds/{round_id}", status_code=204)
def patch_round(  # noqa: PLR0913 - as change_round
    application_id: int,
    round_id: int,
    body: dict[str, object],
    session: _Session,
    request: Request,
    later: BackgroundTasks,
) -> None:
    """Change only the values sent: of two changes that overlap, both stand. The prep sheet starts
    as in change_round."""
    with session.begin():
        try:
            starts = rounds.change(_locked_round(session, application_id, round_id), body)
        except ValidationError as error:
            raise HTTPException(422, "the round would not be valid") from error
    if starts:
        _prepare_sheet(request, later, application_id, round_id)


@router.post("/applications/{application_id}/rounds/{round_id}/prep-sheet", status_code=202)
def prepare_again(
    application_id: int, round_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Prepare the round's sheet again, in the background; the one it has stays until the new one is
    ready. 409 for a round not planned, or whose sheet is being prepared."""
    _watch(request)
    with session.begin():
        if _locked_round(session, application_id, round_id).status != "planned":
            raise HTTPException(409, f"Interview round {round_id} is not planned.")
    if not _prepare_sheet(request, later, application_id, round_id):
        raise HTTPException(409, f"The prep sheet of round {round_id} is being prepared.")


@router.delete("/applications/{application_id}/rounds/{round_id}", status_code=204)
def delete_round(application_id: int, round_id: int, session: _Session) -> None:
    """Delete an interview round; the interview stays recorded."""
    with session.begin():
        session.delete(_locked_round(session, application_id, round_id))


@router.put("/applications/{application_id}/rounds/{round_id}/debrief")
def save_debrief(  # noqa: PLR0913 - the round, its debrief, and what starts the next prep sheet
    application_id: int,
    round_id: int,
    body: debrief.Written,
    session: _Session,
    request: Request,
    later: BackgroundTasks,
) -> debrief.Saved:
    """Save the candidate's debrief of an interview round, on a refused application too, with the
    questions to work on and the next round it gives, whose prep sheet is prepared next when it is
    a new one. 409, its code as the detail, and nothing saved, when it may not be."""
    with session.begin():
        application = _locked(session, application_id)
        if application.state not in (ApplicationState.SENT, ApplicationState.REFUSED):
            raise HTTPException(409, f"Application {application_id} is {application.state}.")
        round = _own_round(session, application_id, round_id)
        try:
            added = debrief.save(session, application, round, body)
        except debrief.NotSaved as error:
            raise HTTPException(409, str(error)) from None
        except ValidationError as error:
            raise HTTPException(422, "the next round would not be valid") from error
        saved = debrief.Saved(version=round.debrief["version"] if round.debrief else 0)
        added_id = added.id if added else None
    if added_id is not None:
        _prepare_sheet(request, later, application_id, added_id)
    return saved


@router.post("/applications/{application_id}/exchange", status_code=204)
def record_exchange(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Record that the company is in touch with the candidate, a call or a message included."""
    _date(session, request, later, application_id, "exchange", undo=False)


@router.delete("/applications/{application_id}/exchange", status_code=204)
def undo_exchange(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Undo a recorded exchange."""
    _date(session, request, later, application_id, "exchange", undo=True)


class ArchiveRequest(BaseModel):
    """Why the candidate archives a sent application: any reasons, none included, and a note."""

    model_config = ConfigDict(extra="forbid")
    reasons: list[ArchiveReason] = Field(max_length=7)
    note: str | None = Field(default=None, max_length=2000)


@router.post("/applications/{application_id}/archive", status_code=204)
def archive(
    application_id: int,
    body: ArchiveRequest,
    session: _Session,
    request: Request,
    later: BackgroundTasks,
) -> None:
    """Archive a sent application: it stays sent, its reasons are a label, and Notion follows."""
    s = request.app.state
    with session.begin():
        application = _sent(session, application_id)
        if application.archived_at is not None:
            raise HTTPException(409, f"Application {application_id} is archived already.")
        application.archived_at = utc(s.clock())
        label = Label(
            user_id=LOCAL_USER_ID,
            offer_id=application.offer_id,
            application_id=application_id,
            level="application",
            decision="archived",
            reasons=list(body.reasons),
            note=body.note,
            correction=False,
        )
        session.add(label)
    later.add_task(
        notion.write_progress_in_background, s.engine, s.data_dir, application_id, "archive"
    )


@router.delete("/applications/{application_id}/archive", status_code=204)
def undo_archive(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Undo an archive, and Notion follows."""
    with session.begin():
        application = _sent(session, application_id)
        if application.archived_at is None:
            raise HTTPException(409, f"Application {application_id} is not archived.")
        application.archived_at = None
    s = request.app.state
    later.add_task(
        notion.write_progress_in_background, s.engine, s.data_dir, application_id, "archive"
    )
