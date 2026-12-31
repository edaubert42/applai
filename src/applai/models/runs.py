"""The record of what happened: the moves of states and the agent calls."""

from datetime import datetime

from sqlalchemy import ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column

from applai.models.base import Base, utc_now


class StateChange(Base):
    """One move of an offer, or of its application, from one state to another."""

    __tablename__ = "state_changes"
    __table_args__ = (
        Index("ix_state_changes_application_id", "application_id"),
        Index("ix_state_changes_user_states", "user_id", "from_state", "to_state"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id"))
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id"))
    from_state: Mapped[str | None]  # none for the first state
    to_state: Mapped[str]
    actor: Mapped[str]
    changed_at: Mapped[datetime] = mapped_column(default=utc_now)


class AgentRun(Base):
    """One agent call, as the trace of its offer keeps it (applai.trace).

    outcome is "ok", the kind of the error, "running" while it runs, or "interrupted" when
    applAI stopped during it. A failed run has no tokens and no cost.
    """

    __tablename__ = "agent_runs"
    __table_args__ = (Index("ix_agent_runs_user_agent_started", "user_id", "agent", "started_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id"), index=True)
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id"))
    agent: Mapped[str]
    model: Mapped[str]  # the model that ran, or the spec's when the run failed
    effort: Mapped[str | None]  # pinned effort for the run; none for older runs or refusals
    started_at: Mapped[datetime]
    duration_ms: Mapped[int]
    input_tokens: Mapped[int | None]  # cached input included
    output_tokens: Mapped[int | None]
    cost_usd: Mapped[float | None]  # estimated at API list price
    outcome: Mapped[str]
