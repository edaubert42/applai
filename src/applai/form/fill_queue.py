"""Whose turn it is to fill an application: code's (applai.apply.code_fill, ADR 0019) or the
form_filler agent's (applai.form.form_filler, ADR 0013). waiting says the agent is to fill it;
code_fills_first, code_fills, choices_left and left_to_agent split a form code read between code
and the agent, its last page's reports keyed by page_keys (planned_reports as a plan is stored);
option_missing and missing_rows list the rows the site lacks (copilot's status, #1128);
form_filled moves a form filled. room says whether the agent may start on one more application,
waits which cap each waiting application stands behind: at most filling_agents_max runs and
final_validation_max applications waiting for final validation (the runs included). This module
imports neither of the two fillers."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner
from applai.form.code_fields import FillAction, choice_fields
from applai.form.fill_files import lists_cvs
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
    again (FILL_AGAIN_STATES); a form code read, once code reported its plan (ADR 0019); one the
    candidate took over, only at their ask to fill again (ADR 0026)."""
    again = application.state in FILL_AGAIN_STATES and application.fill_again_at is not None
    checked = application.state == ApplicationState.ANSWERS_CHECKED
    return (
        ((checked and application.copilot_taken_over_at is None) or again)
        and application.fill_plan is not None
        and application.fill_error is None
        and not (application.copilot_at is not None and application.copilot_tab_id is None)
        and not code_fills(application)
    )


def code_fills_first(application: Application) -> bool:
    """Whether code fills a form it read before the agent, on its first fill, planned."""
    checked = application.state == ApplicationState.ANSWERS_CHECKED
    return checked and application.fill_plan is not None and application.code_read


# Before a field's key: its file was replaced and no post has handed it to the page yet.
NEW_FILE = "new:"
# Alone: code types the texts saved from an earlier tab. Before a field's key: not in that field,
# its answer adjusted since.
SAVED = "saved:"


def report_keys(fields: list[dict[str, Any]]) -> dict[int, str]:
    """Each field's key in code_fill_reports, "<page>:<its index among the page's fields>", by
    its index in fields; a form read at once is page 1."""
    seen: dict[Any, int] = {}
    keys: dict[int, str] = {}
    for i, field in enumerate(fields):
        n = seen[field.get("page")] = seen.get(field.get("page"), -1) + 1
        keys[i] = f"{field.get('page') or 1}:{n}"
    return keys


def page_keys(fields: list[dict[str, Any]]) -> dict[int, str]:
    """The report_keys of the last page's fields, the one code fills (pages join in order)."""
    page = fields[-1].get("page") if fields else None
    return {i: k for i, k in report_keys(fields).items() if fields[i].get("page") == page}


def option_missing(application: Application) -> list[dict[str, Any]]:
    """The plan's actions on a form code read whose rows the site's options lack, on any page."""
    keys, reported = report_keys(application.fields_to_fill), application.code_fill_reports or {}
    plan = application.fill_plan or []
    return [a for a in plan if reported.get(keys.get(a["field"], "")) == "option_missing"]


class Missing(BaseModel):
    """A field code filled whose rows the site's options lack: its label, the labels tried."""

    label: str
    tried: list[str]


def missing_rows(application: Application) -> list[Missing]:
    """Each action reported option_missing, with each of its rows then their alternatives."""
    missing: list[Missing] = []
    for action in map(FillAction.model_validate, option_missing(application)):
        rows = [action.value] if isinstance(action.value, str) else action.value
        more = action.alternatives or [[] for _ in rows]  # aligned with its rows
        tried = [label for row, others in zip(rows, more, strict=True) for label in [row, *others]]
        missing.append(Missing(label=action.label, tried=tried))
    return missing


def planned_reports(application: Application) -> dict[str, str] | None:
    """code_fill_reports as a plan is stored: the last page's, kept by their field's index in
    the read, go under its index in fields_to_fill (read_at), a field's marks (NEW_FILE, SAVED)
    too; the turned pages' stay."""
    reports, read = application.code_fill_reports, page_keys(application.form_fields or [])
    if not reports or not read:
        return reports
    new = page_keys(application.fields_to_fill)
    at = {read[r]: new[i] for i, r in application.read_at.items() if r in read}
    moved = {mark + old: mark + key for old, key in at.items() for mark in ("", NEW_FILE, SAVED)}
    page = next(iter(read.values())).split(":")[0]
    return {moved.get(k, k): v for k, v in reports.items() if k in moved or k.split(":")[0] != page}


def code_fills(application: Application) -> bool:
    """Whether code has not reported yet an action of its first fill's plan on the last page,
    or turns a Workday form's pages, every action held and no choice field left
    (applai.apply.code_fill.code_turns): the agent waits, as two fillers never type in one tab."""
    keys, reported = page_keys(application.fields_to_fill), application.code_fill_reports or {}
    plan = application.fill_plan or []
    unreported = any(keys[a["field"]] not in reported for a in plan if a["field"] in keys)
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
    of the last page code did not report held (a turned page held whole), nor on Workday
    option_missing: no option holds the row, and code turns the page (#1128). An older plan's
    pick of a CV the site keeps is left out."""
    fields = application.fields_to_fill
    listed = {i for i, field in enumerate(fields) if lists_cvs(field)}
    plan = [
        action
        for action in application.fill_plan or []
        if action["kind"] != "choose" or action["field"] not in listed
    ]
    if not code_fills_first(application):
        return plan
    keys, reported = page_keys(fields), application.code_fill_reports or {}
    done = ("held", "option_missing") if on_workday(application.form_url or "") else ("held",)
    return [a for a in plan if a["field"] in keys and reported.get(keys[a["field"]]) not in done]


def form_filled(session: Session, application: Application) -> None:
    """Move an application whose form was just filled, in the caller's session: to filled; or,
    filled again, a form checked or validated back to reviewed, its ask ended and its send
    authorization and send error dropped (ADR 0003). Counts the fill and drops the last Review's
    result: Review keeps only the latest fill's (applai.form.review_form). A field filled shows
    the plan's text: those it replaced (applai.apply.code_refill) are forgotten, but not in one
    left unfilled, or not reported, which still shows the old one. Raises TransitionError."""
    filled = application.filled_fields or []
    typed = {f["field"] for f in filled if f.get("value") and not f.get("unfilled")}
    if plan := application.fill_plan:
        application.fill_plan = [
            {k: v for k, v in a.items() if k != "replaces" or a["field"] not in typed} for a in plan
        ]
    again = application.fill_again_at is not None
    application.fill_again_at = None
    application.fill_count += 1
    application.form_agent_error = application.form_agent_reason = None  # a read again's
    application.review_problems = application.review_error = None
    if not again:
        move(session, application, ApplicationState.FILLED, Actor.FILLING)
        return
    if application.state in (ApplicationState.FORM_CHECKED, ApplicationState.VALIDATED):
        move(session, application, ApplicationState.REVIEWED, Actor.FILLING)
    application.send_authorized_at = application.send_error = None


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
    candidate_states = (ApplicationState.ANSWERS_CHECKED, *FILL_AGAIN_STATES)
    queue = session.scalars(
        select(Application).where(
            Application.user_id == LOCAL_USER_ID,
            Application.state.in_(candidate_states),
            Application.fill_plan.is_not(None),
            Application.fill_error.is_(None),
        )
    ).all()
    if not queue:
        return {}
    try:
        at_once, to_validate = filling_agents_max(data_dir), final_validation_max(data_dir)
    except SettingsError:
        return {}
    stood: dict[int, FillWait] = {}
    filled = _to_validate(session, None)
    for application in queue:
        if not waiting(application) or running.get(application.id) == FORM_FILLER:
            continue
        own = application.state in TO_VALIDATE  # a fill again's own application counts once
        if held + 1 > at_once:
            stood[application.id] = FillWait(cap="filling_agents_max", count=held, max=at_once)
        elif held + 1 + (filled - own) > to_validate:
            stood[application.id] = FillWait(
                cap="final_validation_max", count=held + (filled - own), max=to_validate
            )
    return stood
