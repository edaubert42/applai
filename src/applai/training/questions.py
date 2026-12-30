"""The questions a round's training asks, the candidate's attempts at them, and where it stands.

A round asks the questions of its prep sheet, then those the candidate added, tried or marked in it
and, while it is planned, every question they marked to work on in another round, of any company. A
question keeps its id from round to round, and its attempts and mark with it. Where the training
stands is computed at each read and never stored, so every tab starts at the same question.
The functions that write do it in the caller's session, under the database's write lock.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.models import InterviewRound, TrainingAttempt, TrainingQuestion
from applai.text import reads_english
from applai.trace import INTERRUPTED

Language = Literal["fr", "en"]
Mark = Literal["ready", "to_work_on"]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Added(_Body):
    """A question the candidate adds, in the language the training asks in then."""

    text: str = Field(min_length=1, max_length=500)
    language: Language


class Answered(_Body):
    answer: str = Field(min_length=1, max_length=10_000)


class Marked(_Body):
    mark: Mark | None  # none takes the mark back


class Attempt(BaseModel):
    """An attempt as the page shows it. here: made for this round, not an earlier one."""

    id: int
    here: bool
    answer: str
    feedback: dict[str, Any] | None  # applai.training.agent.stored
    error: str | None  # why there is none
    running: bool
    created_at: datetime

    @field_serializer("created_at")
    def _utc(self, value: datetime) -> str:
        return value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Question(BaseModel):
    """A question as the page shows it, with every attempt at it, oldest first. done: the round has
    a feedback on it, or the candidate says it is ready. suggested: in the demo alone, an answer
    whose feedback is recorded."""

    id: int
    origin: Literal["sheet", "added", "other_round"]
    text: str
    language: str
    translation: str | None  # the text in the other language
    translation_error: str | None
    translating: bool
    mark: str | None
    done: bool
    attempts: list[Attempt]
    suggested: str | None = None


class Training(BaseModel):
    """A round's training. next: the question to go on with, none once each is done."""

    questions: list[Question]
    next: int | None


def _asked(round: InterviewRound) -> list[dict[str, Any]]:
    """The questions of the round's prep sheet, each with its id once take gave it one."""
    return round.prep_sheet["questions"] if round.prep_sheet else []


def untaken(round: InterviewRound) -> bool:
    """Whether the prep sheet has a question take has not stored: the sheet is new."""
    return any("id" not in item for item in _asked(round))


def take(session: Session, round: InterviewRound) -> None:
    """Store the questions of the round's prep sheet, and write their ids on it. One the round asks
    already, word for word, is the same question: a sheet prepared again keeps its attempts."""
    asked = _asked(round)
    mine = TrainingQuestion.round_id == round.id
    known = [*session.scalars(select(TrainingQuestion).where(mine)), *_of(session, round)]
    ids = {question.text: question.id for question in reversed(known)}
    language = "en" if reads_english(" ".join(item["question"] for item in asked)) else "fr"
    taken: list[dict[str, Any]] = []
    for item in asked:
        id = item.get("id") or ids.pop(item["question"], None)
        if id is None:
            id = _add(session, round, item["question"], language, added=False)
        taken.append(item | {"id": id})
    round.prep_sheet = (round.prep_sheet or {}) | {"questions": taken}


def _add(session: Session, round: InterviewRound, text: str, language: str, added: bool) -> int:
    question = TrainingQuestion(
        user_id=round.user_id, round_id=round.id, added=added, language=language, text=text
    )
    session.add(question)
    session.flush()
    return question.id


def add(session: Session, round: InterviewRound, body: Added) -> None:
    """Add a question of the candidate's to the round's training."""
    _add(session, round, body.text, body.language, added=True)


def _of(session: Session, round: InterviewRound) -> list[TrainingQuestion]:
    """The questions the round asks: the prep sheet's in its order, then the others, oldest
    first."""
    question = TrainingQuestion
    on_sheet = [item["id"] for item in _asked(round) if "id" in item]
    tried = select(TrainingAttempt.question_id).where(TrainingAttempt.round_id == round.id)
    asks = (
        question.id.in_(on_sheet)
        | question.id.in_(tried)
        | ((question.round_id == round.id) & question.added)
        | (question.marked_round_id == round.id)
    )
    if round.status == "planned":
        asks |= question.mark == "to_work_on"
    mine = question.user_id == round.user_id
    found = session.scalars(select(question).where(mine, asks).order_by(question.id))
    rank = {id: at for at, id in enumerate(on_sheet)}
    return sorted(found, key=lambda question: rank.get(question.id, len(rank)))


def training(
    session: Session, round: InterviewRound, running: set[int], translating: set[int]
) -> Training:
    """The round's training. running: the attempts whose feedback is being written now;
    translating: the questions being translated."""
    found = _of(session, round)
    attempts: dict[int, list[TrainingAttempt]] = {question.id: [] for question in found}
    of_these = TrainingAttempt.question_id.in_(attempts)
    for attempt in session.scalars(
        select(TrainingAttempt).where(of_these).order_by(TrainingAttempt.id)
    ):
        attempts[attempt.question_id].append(attempt)
    on_sheet = {item.get("id") for item in _asked(round)}
    questions = [
        Question(
            id=question.id,
            origin="sheet" if question.id in on_sheet else _origin(question, round),
            text=question.text,
            language=question.language,
            translation=question.translation,
            translation_error=question.translation_error,
            translating=question.id in translating,
            mark=question.mark,
            done=question.mark == "ready"
            or any(a.feedback and a.round_id == round.id for a in attempts[question.id]),
            attempts=[
                Attempt(
                    id=attempt.id,
                    here=attempt.round_id == round.id,
                    answer=attempt.answer,
                    feedback=attempt.feedback,
                    error=attempt.error,
                    running=attempt.id in running,
                    created_at=attempt.created_at,
                )
                for attempt in attempts[question.id]
            ],
        )
        for question in found
    ]
    return Training(questions=questions, next=_next(questions))


def _origin(
    question: TrainingQuestion, round: InterviewRound
) -> Literal["sheet", "added", "other_round"]:
    if question.round_id != round.id:
        return "other_round"
    return "added" if question.added else "sheet"  # an earlier sheet of this round


def _next(questions: Sequence[Question]) -> int | None:
    """Where the candidate stopped: the question they last tried here while it has no feedback,
    else the first not done after it, back to the start at the end."""
    last = [max((a.id for a in q.attempts if a.here), default=0) for q in questions]
    at = last.index(max(last)) if last else 0
    return next((q.id for q in [*questions[at:], *questions[:at]] if not q.done), None)


def of_user(session: Session, round: InterviewRound, question_id: int) -> TrainingQuestion | None:
    """The candidate's question, whichever round asked it first; none when it is not theirs."""
    question = session.get(TrainingQuestion, question_id)
    return question if question is not None and question.user_id == round.user_id else None


def mark(round: InterviewRound, question: TrainingQuestion, body: Marked) -> None:
    question.mark, question.marked_round_id = body.mark, round.id


def work_on(
    session: Session, round: InterviewRound, hard: Sequence[str], no_more: Sequence[str]
) -> None:
    """Mark to work on the questions that were hard in the round: the one it asks already in the
    same words, or one marked so in another round, else a new one. Take that mark back from
    those that no longer are, unless the candidate changed it, or gave it in another round; one
    hard in another round's debrief keeps it, as that round's."""
    question = TrainingQuestion
    mine = question.user_id == round.user_id
    marked = session.scalars(select(question).where(mine, question.mark == "to_work_on"))
    first_asked = session.scalars(select(question).where(question.round_id == round.id))
    known = {found.text: found for found in [*marked, *first_asked, *_of(session, round)]}
    language = "en" if reads_english(" ".join(hard)) else "fr"
    for text in dict.fromkeys(hard):
        if text not in known:
            id = _add(session, round, text, language, added=True)
            known[text] = session.get_one(TrainingQuestion, id)
        mark(round, known[text], Marked(mark="to_work_on"))
    for text in no_more:
        found = known.get(text)
        if found and (found.mark, found.marked_round_id) == ("to_work_on", round.id):
            other = _hard_elsewhere(session, round, text)
            if other is None:
                found.mark = None
            else:
                found.marked_round_id = other


def _hard_elsewhere(session: Session, round: InterviewRound, text: str) -> int | None:
    """Another round of the candidate whose debrief has the question hard, if any."""
    others = select(InterviewRound).where(
        InterviewRound.user_id == round.user_id, InterviewRound.id != round.id
    )
    for other in session.scalars(others):
        asked: list[dict[str, Any]] = other.debrief["questions"] if other.debrief else []
        if any(one["hard"] and one["text"] == text for one in asked):
            return other.id
    return None


def attempt(
    session: Session, round: InterviewRound, question: TrainingQuestion, body: Answered
) -> int:
    """Store the answer as a new attempt with no feedback yet, and give its id. The same answer
    sent again before its feedback is there is the same attempt: a retry makes no second one."""
    of_it = select(TrainingAttempt).where(TrainingAttempt.question_id == question.id)
    last = session.scalars(of_it.order_by(TrainingAttempt.id.desc()).limit(1)).first()
    unread = last is not None and last.round_id == round.id and last.feedback is None
    if last is not None and unread and last.answer == body.answer:
        return last.id
    stored = TrainingAttempt(
        user_id=round.user_id,
        question_id=question.id,
        round_id=round.id,
        answer=body.answer,
        error=INTERRUPTED,
    )
    session.add(stored)
    session.flush()
    return stored.id


def of_round(session: Session, round: InterviewRound, attempt_id: int) -> TrainingAttempt | None:
    """The attempt, when it was made for this round."""
    found = session.get(TrainingAttempt, attempt_id)
    return found if found is not None and found.round_id == round.id else None
