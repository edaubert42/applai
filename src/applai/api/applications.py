"""The routes of the Applications dashboard: the board, a trace, a refusal, an interview, an
exchange with the company."""

# The helpers the modules share keep their underscore, as in app.py before the split.
# pyright: reportPrivateUsage=false

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from sqlalchemy.orm import Session

from applai import trace
from applai.agents import locked_subject
from applai.api.deps import _company_logos, _Session
from applai.applications import Board, board
from applai.chrome.extension import open_tabs
from applai.control import supervisor
from applai.database import hold_write_lock
from applai.form import fill_queue
from applai.models import LOCAL_USER_ID, Application
from applai.models.base import utc
from applai.orchestrator import Actor, ApplicationState, move
from applai.texts import form_reader
from applai.watch import glassdoor, notion
from applai.watch.scan import Watch

router = APIRouter(prefix="/api")


@router.get("/applications")
def applications(session: _Session, request: Request) -> Board:
    """The candidate's applications: in progress, waiting, interviews, exchanges, sent,
    refused, dropped, archived."""
    watch: Watch | None = request.app.state.watch
    running = watch.runner.running() if watch else {}
    blocked = supervisor.blocked(session, LOCAL_USER_ID)
    waits = fill_queue.waits(session, request.app.state.data_dir, running)
    statuses = notion.applied_statuses(request.app.state.data_dir)
    tabs = open_tabs(request)
    found = board(session, LOCAL_USER_ID, tabs, running, blocked, waits, statuses)
    rows = [*found.in_progress, *found.waiting, *found.sent, *found.refused, *found.dropped]
    rows += [*found.interviews, *found.exchanges, *found.archived]
    rated = glassdoor.ratings(session, LOCAL_USER_ID, [row.company for row in rows])
    for row in rows:
        row.glassdoor = rated.get(row.company)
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


def _locked(session: Session, application_id: int) -> Application:
    """The candidate's application, read under the write lock; 404 when unknown."""
    hold_write_lock(session)
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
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
        if not undo and application.refusal_quote is not None:  # confirmed: no notice left
            application.refusal_seen_at = utc(request.app.state.clock())
        if undo:  # not a refusal, says the candidate: no longer shown as one, sure or probable
            application.refusal_quote = application.refusal_received_at = None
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
        application = _locked(session, application_id)
        if application.state != ApplicationState.SENT:
            raise HTTPException(409, f"Application {application_id} is {application.state}.")
        if (getattr(application, column) is None) == undo:
            found = f"no {fact}" if undo else f"an {fact} already"
            raise HTTPException(409, f"Application {application_id} has {found} recorded.")
        setattr(application, column, None if undo else utc(request.app.state.clock()))
    s = request.app.state
    later.add_task(notion.write_progress_in_background, s.engine, s.data_dir, application_id, fact)


@router.post("/applications/{application_id}/interview", status_code=204)
def record_interview(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Record that the company invited the candidate to an interview, and Notion follows."""
    _date(session, request, later, application_id, "interview", undo=False)


@router.delete("/applications/{application_id}/interview", status_code=204)
def undo_interview(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Undo a recorded interview, and Notion follows."""
    _date(session, request, later, application_id, "interview", undo=True)


@router.post("/applications/{application_id}/exchange", status_code=204)
def record_exchange(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Record that the company is in touch with the candidate, a call or a message included, and
    Notion follows."""
    _date(session, request, later, application_id, "exchange", undo=False)


@router.delete("/applications/{application_id}/exchange", status_code=204)
def undo_exchange(
    application_id: int, session: _Session, request: Request, later: BackgroundTasks
) -> None:
    """Undo a recorded exchange, and Notion follows."""
    _date(session, request, later, application_id, "exchange", undo=True)
