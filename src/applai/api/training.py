"""The routes of the training on an interview round: its questions, the attempts, their feedback."""

# The helpers the modules share keep their underscore, as in app.py before the split.
# pyright: reportPrivateUsage=false

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from sqlalchemy.orm import Session

from applai.agents import AlreadyRunning
from applai.api.applications import _known, _locked_round
from applai.api.deps import _Session, _watch
from applai.database import hold_write_lock
from applai.demo import demo_training
from applai.models import InterviewRound, TrainingQuestion
from applai.training import questions, run
from applai.training.agent import FEEDBACK, TRANSLATION
from applai.watch.scan import Watch

router = APIRouter(prefix="/api/applications/{application_id}/rounds/{round_id}/training")


def _round(session: Session, application_id: int, round_id: int) -> InterviewRound:
    """The round, whatever the application's state; 404 when it is not one of its own."""
    _known(session, application_id)
    round = session.get(InterviewRound, round_id)
    if round is None or round.application_id != application_id:
        raise HTTPException(404, "no such interview round")
    return round


@router.get("")
def training(
    application_id: int, round_id: int, session: _Session, request: Request
) -> questions.Training:
    """The round's training, whatever its state: a refusal keeps it. The first read of a new prep
    sheet stores its questions."""
    watch: Watch | None = request.app.state.watch
    running = run.going(watch.runner, FEEDBACK) if watch else set[int]()
    translating = run.going(watch.runner, TRANSLATION) if watch else set[int]()
    with session.begin():
        new = questions.untaken(_round(session, application_id, round_id))
    with session.begin():
        if new:
            hold_write_lock(session)
        round = _round(session, application_id, round_id)
        if new:
            questions.take(session, round)
        found = questions.training(session, round, running, translating)
    return demo_training.suggest(found) if request.app.state.demo else found


@router.post("/questions", status_code=204)
def add_question(
    application_id: int, round_id: int, body: questions.Added, session: _Session
) -> None:
    """Add a question of the candidate's to the round's training."""
    with session.begin():
        questions.add(session, _locked_round(session, application_id, round_id), body)


def _question(session: Session, round: InterviewRound, question_id: int) -> TrainingQuestion:
    found = questions.of_user(session, round, question_id)
    if found is None:
        raise HTTPException(404, "no such question")
    return found


@router.put("/questions/{question_id}/mark", status_code=204)
def mark_question(
    application_id: int, round_id: int, question_id: int, body: questions.Marked, session: _Session
) -> None:
    """Mark a question ready or to work on, or take the mark back."""
    with session.begin():
        round = _locked_round(session, application_id, round_id)
        questions.mark(round, _question(session, round, question_id), body)


@router.post("/questions/{question_id}/translation", status_code=202)
def translate(  # noqa: PLR0913 - the question, and what starts its run
    application_id: int,
    round_id: int,
    question_id: int,
    session: _Session,
    request: Request,
    later: BackgroundTasks,
) -> None:
    """Write the question in the other language, in the background; nothing more starts while it is
    being written, or once it is."""
    runner, s = _watch(request).runner, request.app.state
    with session.begin():
        _question(session, _locked_round(session, application_id, round_id), question_id)
    try:
        lock = run.lock(runner, TRANSLATION, question_id, application_id)
    except AlreadyRunning:
        return
    later.add_task(run.write_translation, s.engine, runner, application_id, question_id, lock)


def _start_feedback(
    request: Request, later: BackgroundTasks, application_id: int, attempt_id: int
) -> None:
    """Write the attempt's feedback in the background, under a lock the task releases; nothing more
    starts while it is being written."""
    runner, s = _watch(request).runner, request.app.state
    try:
        lock = run.lock(runner, FEEDBACK, attempt_id, application_id)
    except AlreadyRunning:
        return
    task = run.write_feedback
    later.add_task(task, s.engine, s.data_dir, runner, application_id, attempt_id, lock)


@router.post("/questions/{question_id}/attempts", status_code=202)
def answer(  # noqa: PLR0913 - the question, the answer, and what starts its feedback
    application_id: int,
    round_id: int,
    question_id: int,
    body: questions.Answered,
    session: _Session,
    request: Request,
    later: BackgroundTasks,
) -> None:
    """Store an answer as a new attempt, then write its feedback in the background."""
    _watch(request)  # none can come: nothing is stored
    with session.begin():
        round = _locked_round(session, application_id, round_id)
        attempt = questions.attempt(session, round, _question(session, round, question_id), body)
    _start_feedback(request, later, application_id, attempt)


@router.post("/attempts/{attempt_id}/feedback", status_code=202)
def ask_feedback_again(  # noqa: PLR0913 - as answer
    application_id: int,
    round_id: int,
    attempt_id: int,
    session: _Session,
    request: Request,
    later: BackgroundTasks,
) -> None:
    """Write the feedback of an attempt whose last run failed: the same attempt, never a second one.
    One that has its feedback keeps it."""
    with session.begin():
        round = _locked_round(session, application_id, round_id)
        if questions.of_round(session, round, attempt_id) is None:
            raise HTTPException(404, "no such attempt")
    _start_feedback(request, later, application_id, attempt_id)
