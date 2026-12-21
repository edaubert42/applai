"""Seed the demo's fictional decision history through the real gates and move() (issue #386).

Reads demo/candidate/history.yaml and writes past decisions before the demo's own offers run,
so Insights shows all three autonomy statuses, decline reasons, and answer changes right away.
Every label goes through a gate function and every state change through move(); no agent runs
and nothing is sent. Timestamps are backdated to each entry's date so past applications sort
below the demo's own.
"""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from applai.bench.triage import DEMO_DIR
from applai.demo import demo_fill
from applai.form import validation
from applai.form.validation import DropRequest, FormCheckedRequest
from applai.models import LOCAL_USER_ID, Application, DraftAnswer, Label, Offer, OfferState
from applai.models import StateChange as StateChangeRow
from applai.offers import review
from applai.offers.review import Decision, DecisionRequest, Reason
from applai.orchestrator import Actor, ApplicationState, move
from applai.settings import review_min_score
from applai.texts import correct
from applai.texts.gate.decision import AnswerDecision, AnswerRequest

HISTORY = DEMO_DIR / "history.yaml"


class DemoHistoryError(Exception):
    """A history.yaml file applAI cannot load."""


class HistoryAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=200)
    kind: Literal["question", "cover_letter"] = "question"
    drafted: str = Field(min_length=1, max_length=20000)
    edited: str | None = Field(default=None, max_length=20000)

    @model_validator(mode="after")
    def _valid_edit(self) -> "HistoryAnswer":
        if self.edited is not None and (
            not self.edited.strip() or self.edited.strip() == self.drafted.strip()
        ):
            raise ValueError("edited text must be non-empty and differ from drafted")
        return self


class HistoryApplication(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["sent", "dropped"]
    answers: list[HistoryAnswer] = Field(default_factory=list[HistoryAnswer])
    corrected_fields: list[str] = Field(default_factory=list[str])
    form_note: str | None = Field(default=None, max_length=2000)
    drop_reasons: list[Reason | Literal["offer_closed"]] = Field(
        default_factory=list[Reason | Literal["offer_closed"]]
    )
    drop_note: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _outcome_fields(self) -> "HistoryApplication":
        if self.outcome == "sent" and (self.drop_reasons or self.drop_note is not None):
            raise ValueError("sent application cannot have drop_reasons or drop_note")
        if self.outcome == "dropped":
            if not self.drop_reasons:
                raise ValueError("dropped application needs drop_reasons")
            if self.corrected_fields or self.form_note is not None:
                raise ValueError("dropped application cannot have corrected_fields or form_note")
        return self


class HistoryOffer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: date
    title: str = Field(min_length=1, max_length=200)
    company: str = Field(min_length=1, max_length=200)
    decision: Literal["interested", "not_interested"]
    reasons: list[Reason] = Field(default_factory=list[Reason])
    note: str | None = Field(default=None, max_length=2000)
    screened_rule: str | None = Field(default=None, min_length=1, max_length=200)
    application: HistoryApplication | None = None

    @model_validator(mode="after")
    def _decision_fields(self) -> "HistoryOffer":
        if self.decision == "not_interested":
            if not self.reasons:
                raise ValueError("not_interested needs at least one reason")
            if self.application is not None or self.screened_rule is not None:
                raise ValueError("not_interested cannot have application or screened_rule")
        elif self.reasons or self.application is None:
            raise ValueError("interested needs an application and no reasons")
        return self


class HistoryFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    offers: list[HistoryOffer] = Field(min_length=1)


def load_history(path: Path = HISTORY) -> HistoryFile:
    """Read and validate history.yaml. Raises DemoHistoryError on any problem."""
    try:
        raw = yaml.safe_load(path.read_bytes())
    except OSError as error:
        raise DemoHistoryError(f"{path.name}: cannot be read ({error.strerror})") from None
    except yaml.YAMLError:
        raise DemoHistoryError(f"{path.name}: not valid YAML") from None
    try:
        return HistoryFile.model_validate(raw)
    except ValidationError as error:
        raise DemoHistoryError(f"{path.name}: {error.errors()[0]['msg']}") from None


def seed_history(database: Engine, path: Path = HISTORY) -> None:
    """Write every past offer and application from path into database via gates and move()."""
    history, min_score = load_history(path), review_min_score(DEMO_DIR)
    with Session(database) as session, session.begin():
        for index, entry in enumerate(history.offers):
            _seed_offer(session, index, entry, min_score)


def _stamp(
    session: Session, offer_id: int, at: datetime, seen_sc: set[int], seen_lbl: set[int]
) -> None:
    session.flush()
    sc_ids = session.scalars(select(StateChangeRow.id).where(StateChangeRow.offer_id == offer_id))
    new_sc = [i for i in sc_ids if i not in seen_sc]
    if new_sc:
        session.execute(
            update(StateChangeRow).where(StateChangeRow.id.in_(new_sc)).values(changed_at=at)
        )
        seen_sc.update(new_sc)
    lbl_ids = session.scalars(select(Label.id).where(Label.offer_id == offer_id))
    new_lbl = [i for i in lbl_ids if i not in seen_lbl]
    if new_lbl:
        session.execute(update(Label).where(Label.id.in_(new_lbl)).values(created_at=at))
        seen_lbl.update(new_lbl)


def _seed_offer(session: Session, index: int, entry: HistoryOffer, min_score: int) -> None:
    base = datetime(entry.date.year, entry.date.month, entry.date.day, 9, 0)
    minute, seen_sc, seen_lbl = 0, set[int](), set[int]()

    def step() -> datetime:
        nonlocal minute
        minute += 1
        at = base + timedelta(minutes=minute)
        _stamp(session, offer.id, at, seen_sc, seen_lbl)
        return at

    offer = Offer(
        user_id=LOCAL_USER_ID, url=f"https://jobs.example.org/demo/history/{index + 1:02d}",
        title=entry.title, company=entry.company, state=OfferState.NEW,
        source=demo_fill.SOURCES[index % len(demo_fill.SOURCES)], screened_rule=entry.screened_rule,
    )  # fmt: skip
    session.add(offer)
    session.flush()
    if entry.screened_rule is not None:
        move(session, offer, OfferState.SCREENED_OUT, Actor.WATCH)
        step()
    else:
        move(session, offer, OfferState.DESCRIBED, Actor.WATCH)
        step()
        move(session, offer, OfferState.TRIAGED, Actor.TRIAGE)
        step()
    req = DecisionRequest(decision=Decision(entry.decision), reasons=entry.reasons, note=entry.note)
    review.decide(session, LOCAL_USER_ID, offer.id, req, min_score)
    last_at = step()
    if entry.application is not None:
        last_at = _seed_application(session, offer.id, entry.application, base, step)
    session.execute(
        update(Offer).where(Offer.id == offer.id)
        .values(created_at=base, received_at=base, updated_at=last_at)
    )  # fmt: skip


def _seed_application(
    session: Session, offer_id: int, spec: HistoryApplication, base: datetime,
    step: Callable[[], datetime],
) -> datetime:  # fmt: skip
    app = session.scalars(select(Application).where(Application.offer_id == offer_id)).one()
    if spec.answers or spec.outcome == "sent":
        app.form_fields = [{"label": a.label, "type": "textarea", "required": True, "options": []}
                           for a in spec.answers]  # fmt: skip
        move(session, app, ApplicationState.FORM_CAPTURED, Actor.FORM_CAPTURE)
        step()
        rows = [
            (DraftAnswer(user_id=LOCAL_USER_ID, application_id=app.id, agent_run_id=None,
                         kind=a.kind, field_index=i, label=a.label,
                         sentences=[{"text": a.drafted, "facts": ["F1"]}], text=a.drafted,
                         judge_issues=[], created_at=base), a)
            for i, a in enumerate(spec.answers)
        ]  # fmt: skip
        session.add_all(row for row, _ in rows)
        session.flush()
        move(session, app, ApplicationState.DRAFTED, Actor.DRAFTING)
        step()
        for row, item in rows:
            req = (
                AnswerRequest(decision=AnswerDecision.EDIT, text=item.edited)
                if item.edited is not None
                else AnswerRequest(decision=AnswerDecision.ACCEPT)
            )
            correct.decide(session, LOCAL_USER_ID, app.id, row.id, req)
        correct.check_answers(session, LOCAL_USER_ID, app.id)
        step()

    if spec.outcome == "dropped":
        drop = DropRequest(reasons=spec.drop_reasons, note=spec.drop_note)
        validation.drop_application(session, LOCAL_USER_ID, app.id, drop)
        last_at = step()
    else:
        move(session, app, ApplicationState.FILLED, Actor.FILLING)
        step()
        app.review_problems = []
        move(session, app, ApplicationState.REVIEWED, Actor.REVIEW)
        step()
        form_req = FormCheckedRequest(corrected_fields=spec.corrected_fields, note=spec.form_note)
        validation.check_form(session, LOCAL_USER_ID, app.id, form_req)
        step()
        validation.validate_application(session, LOCAL_USER_ID, app.id)
        step()
        validation.mark_sent(session, LOCAL_USER_ID, app.id)
        last_at = step()
    session.execute(
        update(Application).where(Application.id == app.id)
        .values(created_at=base, updated_at=last_at,
                acknowledged_at=last_at if spec.outcome == "sent" else None)
    )  # fmt: skip
    return last_at
