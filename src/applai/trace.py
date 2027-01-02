"""The trace: every agent call is a row of agent_runs, kept with its offer.

AgentRunner.run_agent() calls record_run() when it is given the database and the offer
the agent works on, as the run starts (outcome running), then finish_run() as it ends;
trace(database, offer_id) reads them back. A run still running when applAI stopped is
marked interrupted at the next start by interrupt_runs().
"""

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_serializer
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.models import AgentRun, Application, Label, Offer, StateChange, Supervision
from applai.orchestrator import ENDED_STATES, READ_AGAIN_STATES, ApplicationState

OK = "ok"
UNEXPECTED = "unexpected"  # a failure that is not an AgentError
RUNNING = "running"  # the run has not ended yet
INTERRUPTED = "interrupted"  # applAI stopped before the run ended


def utc_now() -> datetime:
    """UTC without a time zone, as the database keeps times."""
    return datetime.now(UTC).replace(tzinfo=None)


class Run(BaseModel):
    """One agent call. A failed one has no tokens and no cost."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent: str
    model: str
    effort: str | None = None
    started_at: datetime
    duration_ms: int
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    outcome: str  # "ok", the kind of the error, "running" or "interrupted"


class Trace(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    runs: list[Run]  # in the order they started
    total_cost_usd: float  # estimated; a failed run counts for nothing


class _Step(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    at: datetime

    @field_serializer("at")
    def _utc(self, value: datetime) -> str:
        return value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class RunStep(_Step):
    """An agent run on the timeline."""

    kind: Literal["run"] = "run"
    agent: str
    model: str
    effort: str | None = None
    duration_ms: int
    cost_usd: float | None
    outcome: str


class Rejection(BaseModel):
    """An answer the candidate rejected, or a letter they asked shorter (reason "short")."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    answer_id: int | None  # none, as text, for a label from before migration 0027
    reason: str | None
    text: str | None  # the text turned down


class GateStep(_Step):
    """A decision of the candidate on the timeline, with its label.

    to_state is the state the decision moved the offer or the application to. corrections is
    how many corrections the decision holds: the answers and CV changes the candidate changed
    or rejected, the form fields they fixed, else 1 for a decision against the agents' proposal.
    rejections are the answers gate's, in the order they were made.
    """

    kind: Literal["gate"] = "gate"
    to_state: str
    decision: str | None  # none at the answers gate, which holds one label per answer
    corrections: int
    reasons: list[str]
    rejections: list[Rejection] = []


class SupervisionStep(_Step):
    """What the supervisor did on a failed stage (control.supervisor): a retry, a blocked mark
    with the candidate's step, or its agent's fix, refusal, failure or hand-over, and why."""

    kind: Literal["supervision"] = "supervision"
    action: str  # "retried", "blocked", "fixed", "refused", "failed" or "handed_over"
    stage: str
    error: str  # the failure it acted on
    step: str | None
    reason: str | None = None  # the agent's own words, the refusal, or the failure
    target: str | None = None


class UnfilledField(BaseModel):
    """A field the last fill left unfilled (filled_fields): its code, and the words the tool or
    the hook gave the form_filler, for a field not_found or refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    field: int
    label: str
    unfilled: str
    reason: str | None


class ApplicationTrace(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    steps: list[RunStep | GateStep]  # in time order
    supervisions: list[SupervisionStep] = []  # in time order
    unfilled_fields: list[UnfilledField] = []  # as the last fill reported them
    total_cost_usd: float
    total_duration_ms: int  # the agents' time, not the candidate's waiting


class NotFound(Exception):
    """No application with this id belongs to the candidate."""


# The level of the label a gate records, by the state it moves to (applai.models.Label).
_GATE_LEVELS = {
    "accepted": "offer", "declined": "offer", "later": "offer",
    "form_checked": "form",
    "validated": "application", "sent": "application", "dropped": "application",
}  # fmt: skip
_ANSWER_LEVELS = ("answers", "cv")  # the labels the answers gate closes


def _gate(change: StateChange, labels: list[Label], changes: list[StateChange]) -> GateStep:
    at = change.changed_at
    if change.to_state == "answers_checked":
        # A pass starts where the previous closing of this gate ended.
        since = max(
            (x.changed_at for x in changes if x.to_state == change.to_state and x.changed_at < at),
            default=None,
        )
        mine = [
            x for x in labels
            if x.level in _ANSWER_LEVELS and x.created_at <= at
            and (since is None or x.created_at > since)
        ]  # fmt: skip
        rejections = [
            Rejection(answer_id=x.answer_id, reason=x.note, text=x.rejected_text)
            for x in sorted(mine, key=lambda x: x.id)
            if x.level == "answers" and x.decision == "rejected"
        ]
        return GateStep(
            at=at, to_state=change.to_state, decision=None,
            corrections=sum(x.correction for x in mine), reasons=[], rejections=rejections,
        )  # fmt: skip
    # A rescue (applai.form.validation.rescue_application) records no label of its own.
    rescue = change.from_state == "dropped"
    gate = None if rescue else _GATE_LEVELS.get(change.to_state)
    # An archive moves no state: its label is no gate's.
    level = [x for x in labels if x.level == gate and x.decision != "archived"]
    # move() and its label are written together: the nearest label in time is the gate's.
    label = min(level, key=lambda x: abs(x.created_at - at), default=None)
    if label is None:
        return GateStep(at=at, to_state=change.to_state, decision=None, corrections=0, reasons=[])
    corrections = len(label.reasons) if label.level == "form" else int(label.correction)
    return GateStep(
        at=at, to_state=change.to_state, decision=label.decision,
        corrections=corrections, reasons=list(label.reasons),
    )  # fmt: skip


def application_trace(database: Engine, user_id: int, application_id: int) -> ApplicationTrace:
    """The agent runs of an application's offer and the candidate's gates, in time order.

    A run's own state change is left out, as the run shows it; so is the creation of the
    application, which is the acceptance of its offer. Raises NotFound.
    """
    with Session(database) as session:
        application = session.get(Application, application_id)
        if application is None or application.user_id != user_id:
            raise NotFound(application_id)
        offer_id = application.offer_id
        changes = session.scalars(
            select(StateChange).where(
                StateChange.offer_id == offer_id,
                StateChange.actor == "candidate",
                # The creation of an application comes with the acceptance of its offer.
                StateChange.from_state.is_not(None) | StateChange.application_id.is_(None),
            )
        ).all()
        labels = list(session.scalars(select(Label).where(Label.offer_id == offer_id)))
        gates = [_gate(change, labels, list(changes)) for change in changes]
        supervisions = [
            SupervisionStep.model_validate(s, from_attributes=True)
            for s in session.scalars(
                select(Supervision)
                .where(Supervision.application_id == application_id)
                .order_by(Supervision.id)
            )
        ]
        labels = [str(field["label"]) for field in application.fields_to_fill]
        unfilled = [
            UnfilledField(
                field=f["field"],
                label=labels[int(f["field"])],
                unfilled=f["unfilled"],
                reason=f.get("reason"),
            )
            for f in application.filled_fields or []
            if f.get("unfilled") and f["field"] < len(labels)
        ]
    runs = trace(database, offer_id).runs
    steps: list[RunStep | GateStep] = [
        RunStep(
            at=run.started_at, agent=run.agent, model=run.model, effort=run.effort,
            duration_ms=run.duration_ms, cost_usd=run.cost_usd, outcome=run.outcome,
        )
        for run in runs
    ]  # fmt: skip
    steps += gates
    steps.sort(key=lambda step: (step.at, step.kind == "gate"))
    return ApplicationTrace(
        steps=steps,
        supervisions=supervisions,
        unfilled_fields=unfilled,
        total_cost_usd=sum(run.cost_usd or 0.0 for run in runs),
        total_duration_ms=sum(run.duration_ms for run in runs),
    )


def record_run(
    database: Engine,
    *,
    offer_id: int,
    application_id: int | None,
    run: Run,
) -> int:
    """Record the run and return the id of its row."""
    with Session(database) as session, session.begin():
        user_id = session.scalars(select(Offer.user_id).where(Offer.id == offer_id)).one()
        row = AgentRun(
            user_id=user_id,
            offer_id=offer_id,
            application_id=application_id,
            **run.model_dump(),
        )
        session.add(row)
        session.flush()
        return row.id


def finish_run(database: Engine, run_id: int, run: Run) -> None:
    """Complete the row record_run() wrote as the run started with how it ended."""
    with Session(database) as session, session.begin():
        row = session.get_one(AgentRun, run_id)
        for key, value in run.model_dump().items():
            setattr(row, key, value)


# The error a run cut short leaves on its application, by the state the run kept it in.
_INTERRUPTED_ERRORS = {
    ApplicationState.FORM_CAPTURED: ("draft_error", "interrupted_drafting"),
    ApplicationState.ANSWERS_CHECKED: ("fill_error", "interrupted_filling"),
    ApplicationState.FILLED: ("review_error", "interrupted_review"),
}


def interrupt_runs(database: Engine) -> None:
    """Mark interrupted every run still running: at startup, before any run of this process.

    An application left form_captured, answers_checked or filled gets its stage's error, a
    code the page words, for the candidate's retry; its state does not move. Filling's plan
    is dropped, as after a failed plan. Any other run cut short is marked in the trace only.
    Outside copilot, a fill counted whose Review left neither problems nor error was cut too,
    whatever its run says: no Review runs at startup.
    """
    with Session(database) as session, session.begin():
        for row in session.scalars(select(AgentRun).where(AgentRun.outcome == RUNNING)).all():
            row.outcome = INTERRUPTED
            if row.application_id is None:
                continue
            application = session.get_one(Application, row.application_id)
            # Copilot's tailoring, started at the click: its retry click clears it. Drafting's,
            # outside copilot, is retried with Drafting.
            copilot = application.copilot_at is not None
            if row.agent == "cv_tailoring" and copilot and application.state not in ENDED_STATES:
                application.cv_error = "interrupted_tailoring"
            if row.agent == "form_reader":  # a form read again: its fill and review stay whole
                if application.state in READ_AGAIN_STATES and not copilot:
                    application.form_agent_error = "form_agent_failed"
                continue
            stage = _INTERRUPTED_ERRORS.get(ApplicationState(application.state))
            if stage is None:
                continue
            setattr(application, *stage)
            if application.state == ApplicationState.ANSWERS_CHECKED:
                application.fill_plan = None
        filled = select(Application).where(
            Application.state.in_((ApplicationState.FILLED, ApplicationState.REVIEWED)),
            Application.fill_count > 0,
            Application.copilot_at.is_(None),
        )
        for application in session.scalars(filled):
            if application.review_problems is None and application.review_error is None:
                application.review_error = "interrupted_review"


def trace(database: Engine, offer_id: int) -> Trace:
    """The runs of one offer, in the order they started, with their total estimated cost."""
    with Session(database) as session:
        rows = session.scalars(
            select(AgentRun)
            .where(AgentRun.offer_id == offer_id)
            .order_by(AgentRun.started_at, AgentRun.id)
        )
        runs = [
            Run(
                agent=row.agent,
                model=row.model,
                effort=row.effort,
                started_at=row.started_at,
                duration_ms=row.duration_ms,
                input_tokens=row.input_tokens,
                output_tokens=row.output_tokens,
                cost_usd=row.cost_usd,
                outcome=row.outcome,
            )
            for row in rows
        ]
    return Trace(runs=runs, total_cost_usd=sum(run.cost_usd or 0.0 for run in runs))
