"""The runs of the training's agents, in the background (the agents: applai.training.agent).

Each attempt has its own lock, and so has each question for its translation: two asks that overlap
make one run, and attempts do not wait for each other. From a run's start its row's error is
interrupted, which a restart meanwhile leaves; the run's end replaces it by what it wrote or by why
there is nothing. A row that has its text gets no other run, and nothing tries again by itself. What
becomes of the round or of the application meanwhile changes nothing: the attempt is the
candidate's.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner
from applai.database import hold_write_lock
from applai.models import (
    AgentRun,
    Application,
    InterviewRound,
    Offer,
    TrainingAttempt,
    TrainingQuestion,
)
from applai.profile import ProfileError, load_profile
from applai.run_lock import RunLock
from applai.trace import INTERRUPTED, UNEXPECTED
from applai.training.agent import (
    FEEDBACK_REFUSED,
    feedback_problem,
    feedback_spec,
    stored,
    translation_spec,
)


class _Refused(Exception):
    """Why code refused a feedback: the code its attempt's error keeps, naming facts by id."""


def lock(runner: AgentRunner, agent: str, id: int, application_id: int) -> RunLock:
    """Mark the attempt's feedback (FEEDBACK) or the question's translation (TRANSLATION) as being
    written, or raise AlreadyRunning."""
    return runner.lock(f"{agent}:{id}", application_id=application_id)


def going(runner: AgentRunner, agent: str) -> set[int]:
    """The attempts, or the questions, the agent writes for now. Asked before they are read, so
    that one whose run ends meanwhile still reads as going on, never as interrupted."""
    names = (name.partition(":") for name in runner.locked())
    return {int(id) for name, _, id in names if name == agent}


def write_feedback(  # noqa: PLR0913 - what a run reads, the attempt and its lock
    database: Engine,
    data_dir: Path,
    runner: AgentRunner,
    application_id: int,
    attempt_id: int,
    lock: RunLock,
) -> None:
    """Write the attempt's feedback; lock, the one on it, is released at the end, however it ends.
    A failure is kept as its error."""

    def start(session: Session) -> bool:
        attempt = session.get_one(TrainingAttempt, attempt_id)
        attempt.error = INTERRUPTED if attempt.feedback is None else None
        return attempt.feedback is None

    def end(session: Session, feedback: dict[str, Any] | None, error: str | None) -> None:
        attempt = session.get_one(TrainingAttempt, attempt_id)
        attempt.feedback, attempt.error = feedback, error

    _run(
        database,
        lock,
        start,
        lambda: _feedback(database, data_dir, runner, application_id, attempt_id),
        end,
    )


def write_translation(
    database: Engine, runner: AgentRunner, application_id: int, question_id: int, lock: RunLock
) -> None:
    """Write the question in the other language, as write_feedback does."""

    def start(session: Session) -> bool:
        question = session.get_one(TrainingQuestion, question_id)
        question.translation_error = INTERRUPTED if question.translation is None else None
        return question.translation is None

    def translate() -> str:
        with Session(database) as session:
            question = session.get_one(TrainingQuestion, question_id)
            spec = translation_spec(question.text, "en" if question.language == "fr" else "fr")
            offer_id = session.get_one(Application, application_id).offer_id
        ids = {"offer_id": offer_id, "application_id": application_id}
        return runner.run_agent(spec, database=database, **ids).output["question"]

    def end(session: Session, translation: str | None, error: str | None) -> None:
        question = session.get_one(TrainingQuestion, question_id)
        if question.translation is None:  # else asked for from another application's round too
            question.translation, question.translation_error = translation, error

    _run(database, lock, start, translate, end)


def _run[T](
    database: Engine,
    lock: RunLock,
    start: Callable[[Session], bool],
    write: Callable[[], T],
    end: Callable[[Session, T | None, str | None], None],
) -> None:
    """Under lock: start, which says whether there is something to write, then write with no session
    held open, then end with what it wrote or with why it failed."""
    with lock:
        with Session(database) as session, session.begin():
            hold_write_lock(session)
            if not start(session):
                return
        written, failure = None, None
        try:
            written = write()
        except AgentError as error:
            failure = error.kind.value
        except (ProfileError, _Refused) as error:  # no value of the profile in either
            failure = str(error)
        except Exception:
            failure = UNEXPECTED
        with Session(database) as session, session.begin():
            hold_write_lock(session)
            end(session, written, failure)


def _feedback(
    database: Engine, data_dir: Path, runner: AgentRunner, application_id: int, attempt_id: int
) -> dict[str, Any]:
    profile = load_profile(data_dir)
    with Session(database) as session:
        attempt = session.get_one(TrainingAttempt, attempt_id)
        answer = attempt.answer
        question = session.get_one(TrainingQuestion, attempt.question_id).text
        round = attempt.round_id and session.get(InterviewRound, attempt.round_id)
        application = session.get_one(Application, application_id)
        offer = session.get_one(Offer, application.offer_id)
        offer_id = offer.id
        about = {"title": offer.title, "company": offer.company, "description": offer.description}
        spec = feedback_spec(question, answer, about, round.kind if round else None, profile)
    result = runner.run_agent(
        spec, database=database, offer_id=offer_id, application_id=application_id
    )
    if problem := feedback_problem(result.output, answer, profile):
        with Session(database) as session, session.begin():
            session.get_one(AgentRun, result.run_id).outcome = FEEDBACK_REFUSED
        raise _Refused(f"{FEEDBACK_REFUSED}: {problem}")
    return stored(result.output, profile)
