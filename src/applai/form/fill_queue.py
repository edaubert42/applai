"""Whose turn it is to fill an application: code's (applai.apply.code_fill, ADR 0019) or the
form_filler agent's (applai.form.form_filler, ADR 0013). waiting says the agent is to fill it;
code_fills_first, code_fills, choices_left and left_to_agent split a form code read between code
and the agent; form_filled moves a form filled. room says whether the agent may start on one
more application, waits which cap each waiting application stands behind: at most
filling_agents_max runs and final_validation_max applications waiting for final validation (the
runs included). This module imports neither of the two fillers."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner
from applai.form.code_fields import choice_fields
from applai.models import LOCAL_USER_ID, Application
from applai.orchestrator import FILL_AGAIN_STATES, Actor, ApplicationState, move
from applai.settings import SettingsError, filling_agents_max, final_validation_max
from applai.texts.capture import on_workday

FORM_FILLER = "form_filler"  # the agent that fills in Chrome (applai.form.form_filler)

# The states of a filled form waiting for final validation: it caps the filling agents.
TO_VALIDATE = (ApplicationState.FILLED, ApplicationState.REVIEWED, ApplicationState.FORM_CHECKED)


class FillWait(BaseModel):
    """The cap a waiting fill stands behind: its setting, how many fill its room, its maximum."""

    cap: Literal["filling_agents_max", "final_validation_max"]
    count: int
    max: int


def waiting(application: Application) -> bool:
    """Whether the form_filler agent is to fill the application, whoever read its form (ADR
    0013): planned, and no failure since; answers_checked, or filled once and asked to fill
    again (FILL_AGAIN_STATES); a form code read, once code reported its plan (ADR 0019)."""
    again = application.state in FILL_AGAIN_STATES and application.fill_again_at is not None
    return (
        (application.state == ApplicationState.ANSWERS_CHECKED or again)
        and application.fill_plan is not None
        and application.fill_error is None
        and not (application.copilot_at is not None and application.copilot_tab_id is None)
        and not code_fills(application)
    )


def code_fills_first(application: Application) -> bool:
    """Whether code fills a form it read before the agent, on its first fill, planned."""
    checked = application.state == ApplicationState.ANSWERS_CHECKED
    return checked and application.fill_plan is not None and application.code_read


def code_fills(application: Application) -> bool:
    """Whether code has not reported yet an action of its first fill's plan on a field the page
    has, or turns a Workday form's pages, every action held and no choice field left
    (applai.apply.code_fill.code_turns): the agent waits, as two fillers never type in one tab."""
    at, reported = application.read_at, application.code_fill_reports or {}
    plan = application.fill_plan or []
    unreported = any(str(at[a["field"]]) not in reported for a in plan if a["field"] in at)
    whole = not left_to_agent(application) and not choices_left(application)
    turns = whole and on_workday(application.form_url or "")
    return code_fills_first(application) and (unreported or turns)


def choices_left(application: Application) -> list[int]:
    """The choice fields the agent picks: those with no action of the plan, but on code's first
    fill none the choice_picker picked or left blank (applai.texts.choice_picker)."""
    fields, plan = application.fields_to_fill, application.fill_plan or []
    first = code_fills_first(application)
    picked = {c["field"] for c in application.fill_choices or []} if first else set[int]()
    return [i for i in choice_fields(fields, plan) if i not in picked]


def left_to_agent(application: Application) -> list[dict[str, Any]]:
    """The plan's actions the agent carries out: every one, but on code's first fill only those
    code reported not held, and those on a field the page lacks (a block the plan added)."""
    plan = application.fill_plan or []
    if not code_fills_first(application):
        return plan
    at, reported = application.read_at, application.code_fill_reports or {}
    return [a for a in plan if a["field"] not in at or reported.get(str(at[a["field"]])) != "held"]


def form_filled(session: Session, application: Application) -> None:
    """Move an application whose form was just filled, in the caller's session: to filled; or,
    filled again, a form checked or validated back to reviewed, its ask ended and its old
    problems and send authorization dropped (ADR 0003). Counts the fill: Review keeps only the
    latest fill's result (applai.form.review_form). Raises TransitionError."""
    again = application.fill_again_at is not None
    application.fill_again_at = None
    application.fill_count += 1
    if not again:
        move(session, application, ApplicationState.FILLED, Actor.FILLING)
        return
    if application.state in (ApplicationState.FORM_CHECKED, ApplicationState.VALIDATED):
        move(session, application, ApplicationState.REVIEWED, Actor.FILLING)
    application.review_problems = application.review_error = None
    application.send_authorized_at = None


def room(runner: AgentRunner, engine: Engine, data_dir: Path, application_id: int) -> bool:
    """Whether one more form_filler run on the application, its lock held, stays within
    filling_agents_max runs and final_validation_max applications waiting for final
    validation, runs included; a fill again's own application is counted once. The locks
    are counted first: a run that ends in between has moved its application before."""
    held = runner.held(FORM_FILLER)
    with Session(engine) as session:
        filled = _to_validate(session, application_id)
    return _cap_reached(held - 1, filled, data_dir) is None


def _to_validate(session: Session, application_id: int | None) -> int:
    """How many applications wait for final validation, the one given not counted."""
    return (
        session.scalar(
            select(func.count())
            .select_from(Application)
            .where(Application.user_id == LOCAL_USER_ID, Application.state.in_(TO_VALIDATE))
            .where(Application.id != application_id)
        )
        or 0
    )


def _cap_reached(running: int, filled: int, data_dir: Path) -> FillWait | None:
    """The cap one more run would break, else None: running runs hold their locks, filled
    applications wait for final validation; a run counts on both, as room."""
    at_once, to_validate = filling_agents_max(data_dir), final_validation_max(data_dir)
    if running + 1 > at_once:
        return FillWait(cap="filling_agents_max", count=running, max=at_once)
    if running + 1 + filled > to_validate:
        return FillWait(cap="final_validation_max", count=running + filled, max=to_validate)
    return None


def waits(session: Session, data_dir: Path, running: Mapping[int, str]) -> dict[int, FillWait]:
    """The cap each application waiting for its fill in Chrome stands behind, by id; none for
    one with room, one running, or when a setting is invalid (its fill_error says so)."""
    held = sum(1 for agent in running.values() if agent == FORM_FILLER)
    queue = session.scalars(select(Application).where(Application.user_id == LOCAL_USER_ID))
    stood: dict[int, FillWait] = {}
    filled = _to_validate(session, None)
    for application in queue:
        if not waiting(application) or running.get(application.id) == FORM_FILLER:
            continue
        own = application.state in TO_VALIDATE  # a fill again's own application counts once
        try:
            reached = _cap_reached(held, filled - own, data_dir)
        except SettingsError:
            continue
        if reached is not None:
            stood[application.id] = reached
    return stood
