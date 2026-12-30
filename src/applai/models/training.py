"""The tables of the training on an interview round: its questions and the candidate's attempts."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from applai.models.base import Base, utc_now


def _round() -> Mapped[int | None]:
    """An interview round, none once it is deleted: what was trained on it stays."""
    return mapped_column(ForeignKey("interview_rounds.id", ondelete="SET NULL"), index=True)


class TrainingQuestion(Base):
    """A question the candidate trains on (applai.training.questions), stored once: its attempts
    and its mark hang on its id, never on its words."""

    __tablename__ = "training_questions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    round_id: Mapped[int | None] = _round()  # the one it was first asked for
    added: Mapped[bool]  # by the candidate; else read on the round's prep sheet
    language: Mapped[str]  # fr or en, what text is written in
    text: Mapped[str]
    # The text in the other language, once asked for, and why it is not there: interrupted from
    # the run's start on, until it ends.
    translation: Mapped[str | None]
    translation_error: Mapped[str | None]
    mark: Mapped[str | None]  # ready or to_work_on, the candidate's alone
    marked_round_id: Mapped[int | None] = _round()  # the one it was last marked in
    created_at: Mapped[datetime] = mapped_column(default=utc_now)


class TrainingAttempt(Base):
    """One answer of the candidate to a question, stored before the agent reads it, and never
    replaced by a later one. feedback (applai.training.agent.stored) is none until a run succeeds;
    error says why it is not there: interrupted from the run's start on, until it ends."""

    __tablename__ = "training_attempts"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    question_id: Mapped[int] = mapped_column(ForeignKey("training_questions.id"), index=True)
    round_id: Mapped[int | None] = _round()  # the one it was made for
    answer: Mapped[str]
    feedback: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(default=utc_now)
