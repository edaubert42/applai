"""Code fill, round one (ADR 0019): the form the extension reads in a copilot tab is captured,
the fields code knows without a model are planned, and what holds of them is kept.

POST /api/browser/code-fills/{id} takes the page the extension read in the application's copilot
tab (another tab, or one taken over by hand: 409), its fields as readForm gives them within
FormField's limits (else 422, nothing stored). The extension's origin only reaches it
(applai.app.SameOriginWrites). It answers:

- fill: a created application whose read holds a form is captured from it, as the form_reader
  stores its read, under the database's write lock (two posts capture once); Drafting starts in
  the background and the tab becomes the application's lock. The actions are those code knows
  with no answer and no file (known_actions).
- fill, wait or done: a form code read (captured, and never read in Chrome: read_in_chrome_at
  null): fill with the known actions no report names yet; else wait while Drafting or the plan
  runs, and done when nothing is left for code.
- agent: a created application whose read holds no form (no file field and no Workday apply
  page, or a sign-in page's password field), and the form_reader reads that tab once the form's
  URL step ends, as copilot's start does (applai.texts.form_reader); and a form the form_reader
  reads, or read.

Round two: once the form code read is planned (applai.form.filling), its actions are the plan's
on the fields the page has (a block the plan added is not there), at their index in the read,
an attach carrying the URL that serves its file, as copilot's status gives it.

POST .../filled takes, per action of a form code read, held, option_missing or not_held, and
keeps each action's last report (code_fill_reports), merged under the database's write lock with
what an overlapping report kept: a field with no action, 422 and nothing kept. An action
reported is not sent again: one that does not hold is the form_filler's (ADR 0019). The report
that leaves no action of the plan unreported, every one held, with no choice field left to pick
(choice_fields) and no form_filler running, stores the fields as the form_filler stores them,
moves the application to filled (form_filled) and runs Review; no screenshot is kept: on
copilot the candidate sees the page. Else the form_filler fills, once code reported every
action of the plan (code_fills), only what is left (left_to_agent): two fillers never type in
one tab.

The read's send and google_sign_in are not used yet (#1043). A profile or a workday.yaml applAI
cannot read answers 500, and nothing is stored.
"""

from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from applai.apply.by_hand import BY_HAND
from applai.database import hold_write_lock
from applai.form.browser import (
    FORM_FILLER,
    LOCK_FAILED,
    TAB_LEFT,
    fill_agent_waiting,
    record_extension_version,
)
from applai.form.filling import (
    FillAction,
    by_code,
    choice_fields,
    file_path,
    letter_language,
    listed_fields,
)
from applai.form.workday import workday_rows
from applai.models import LOCAL_USER_ID, Application, Offer
from applai.orchestrator import Actor, ApplicationState, move
from applai.profile import Profile, ProfileError, load_profile
from applai.texts import form_reader
from applai.texts.capture import MAX_FIELDS, FormField, find_form, on_workday

router = APIRouter(prefix="/api/browser", dependencies=[Depends(record_extension_version)])


class PageRead(BaseModel):
    """The page the extension read in a copilot tab."""

    model_config = ConfigDict(extra="forbid")
    tab_id: int = Field(ge=0)
    url: str = Field(max_length=2000, pattern=r"^https?://[^/\s]+")
    fields: list[FormField] = Field(max_length=MAX_FIELDS)
    send: bool  # the page shows a send control
    google_sign_in: bool  # it offers « Sign in with Google »


class CodeFill(BaseModel):
    answer: Literal["fill", "agent", "wait", "done"]
    actions: list[FillAction] = []


class ActionReport(BaseModel):
    """What the extension read back of one action: its value holds, the choice field offers
    none of its options, or another value is there."""

    model_config = ConfigDict(extra="forbid")
    field: int = Field(ge=0)
    outcome: Literal["held", "option_missing", "not_held"]


class FilledReport(BaseModel):
    """What the extension read back after carrying out a fill's actions in a copilot tab."""

    model_config = ConfigDict(extra="forbid")
    tab_id: int = Field(ge=0)
    actions: list[ActionReport] = Field(max_length=MAX_FIELDS)


@router.post("/code-fills/{application_id}")
def code_fill(
    application_id: int, body: PageRead, request: Request, later: BackgroundTasks
) -> CodeFill:
    """What code does next in the copilot tab the extension read (this module's docstring)."""
    s = request.app.state
    if s.watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    reading = s.watch.runner.running().get(application_id) == form_reader.AGENT
    try:
        profile = load_profile(s.data_dir)
        with Session(s.engine) as session, session.begin():
            hold_write_lock(session)  # a second post reads what the first captured
            app = _copilot(session, application_id, body.tab_id)
            created = app.state == ApplicationState.CREATED
            url_step = (app.form_url, app.form_url_error)
            answer = CodeFill(answer="agent")
            if not reading and created and _holds_form(body):
                _capture(session, app, body)
                actions = known_actions(session, app, profile, s.data_dir)
                answer = CodeFill(answer="fill", actions=actions)
            elif _code_read(app):
                answer = _left(session, app, profile, s.data_dir)
    except ProfileError as error:  # its message quotes no value of the profile
        raise HTTPException(500, str(error)) from None
    if created and answer.answer == "fill":
        later.add_task(s.draft, s.engine, s.data_dir, s.watch.runner, application_id)
    elif created and not reading and s.address is not None:
        if url_step == (None, None):  # the start's find_form may still run: read once it ends
            later.add_task(find_form, s.engine, application_id, s.watch.http)
        later.add_task(
            form_reader.read_in_chrome,
            s.engine,
            s.data_dir,
            s.watch.runner,
            application_id,
            s.address,
            s.clock,
            s.draft,
        )
    return answer


@router.post("/code-fills/{application_id}/filled", status_code=204)
def code_filled(
    application_id: int, body: FilledReport, request: Request, later: BackgroundTasks
) -> None:
    """Keep each action's last report on a form code read, merged under the database's write
    lock with what another report kept, and move a form code filled whole to filled, then
    review it (this module's docstring). A field with no action: 422, nothing kept."""
    s = request.app.state
    if s.watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    filling = s.watch.runner.running().get(application_id) == FORM_FILLER
    try:
        profile = load_profile(s.data_dir)
        with Session(s.engine) as session, session.begin():
            hold_write_lock(session)  # an overlapping report reads what this one keeps
            app = _copilot(session, application_id, body.tab_id)
            if not _code_read(app):
                raise HTTPException(
                    409, f"Application {application_id}'s form was not read by code."
                )
            known = {a.field for a in _code_actions(session, app, profile, s.data_dir)}
            unknown = sorted({report.field for report in body.actions} - known)
            if unknown:
                raise HTTPException(422, f"No action fills field {unknown[0]}.")
            reports = {str(report.field): report.outcome for report in body.actions}
            app.code_fill_reports = (app.code_fill_reports or {}) | reports
            filled = not filling and _filled_whole(app)
            if filled:
                app.filled_fields = _filled(session, app, s.data_dir)
                form_filled(session, app)
    except ProfileError as error:  # its message quotes no value of the profile
        raise HTTPException(500, str(error)) from None
    if filled:
        later.add_task(s.review, s.engine, s.data_dir, s.watch.runner, application_id, s.clock)


def _code_read(app: Application) -> bool:
    """Whether the extension's read captured the form (code_fill_reports kept, none yet: empty),
    and the form_reader never read it in Chrome."""
    return app.code_fill_reports is not None and app.read_in_chrome_at is None


def _left(session: Session, app: Application, profile: Profile, data_dir: Path) -> CodeFill:
    """What is left for code in a form it read: its actions with no report yet (one that
    does not hold is the form_filler's, ADR 0019); none, wait while Drafting or the plan runs."""
    reported = app.code_fill_reports or {}
    actions = _code_actions(session, app, profile, data_dir)
    actions = [action for action in actions if str(action.field) not in reported]
    if actions:
        return CodeFill(answer="fill", actions=actions)
    drafting = app.state == ApplicationState.FORM_CAPTURED and app.draft_error is None
    planning = app.state == ApplicationState.ANSWERS_CHECKED and app.fill_plan is None
    return CodeFill(answer="wait" if drafting or (planning and app.fill_error is None) else "done")


def _copilot(session: Session, application_id: int, tab_id: int) -> Application:
    """The copilot application whose tab is tab_id."""
    app = session.get(Application, application_id)
    if app is None or app.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if app.copilot_at is None or app.copilot_tab_id != tab_id:
        raise HTTPException(409, f"Tab {tab_id} is not application {application_id}'s copilot tab.")
    if app.by_hand_at is not None:
        raise HTTPException(409, BY_HAND)  # the candidate applies to it themselves
    return app


def _holds_form(read: PageRead) -> bool:
    """Whether a read holds a form: a file field, or a Workday apply page; a sign-in page's
    password field holds none."""
    kinds = {field.type for field in read.fields}
    workday = on_workday(read.url) and "/apply" in urlsplit(read.url).path and bool(kinds)
    return "password" not in kinds and ("file" in kinds or workday)


def _capture(session: Session, app: Application, read: PageRead) -> None:
    """Store the read as the form_reader stores its own, read_in_chrome_at left null, and lock
    the tab, in the caller's session. The form's URL is the tab's when the start's find_form
    found none yet."""
    app.form_fields = [field.model_dump(exclude_none=True) for field in read.fields]
    app.form_url = app.form_url or read.url
    app.form_url_error = app.form_agent_error = app.form_agent_reason = None
    app.code_fill_reports = dict()  # marks the form code read
    if app.lock_tab != read.tab_id:
        app.lock_tab, app.lock_set_at = read.tab_id, None
    if app.fill_error in (LOCK_FAILED, TAB_LEFT):  # as the next agent's tab clears it
        app.fill_error = None
    move(session, app, ApplicationState.FORM_CAPTURED, Actor.FORM_CAPTURE)


def known_actions(
    session: Session, app: Application, profile: Profile, data_dir: Path
) -> list[FillAction]:
    """What code fills in the captured form with no answer and no file, as plan_fill plans it
    (applai.form.filling): identity, links, phone, and on Workday the rows of workday.yaml outside
    sections. Raises ProfileError for a workday.yaml applAI cannot read."""
    fields = app.form_fields or []
    url = app.form_url or session.get_one(Offer, app.offer_id).url
    rows = workday_rows(data_dir) if on_workday(url) else None
    chosen = listed_fields(fields, rows) if rows else {}
    actions = [
        action for action in by_code(fields, {}, profile, False) if action.field not in chosen
    ]
    actions += [
        FillAction(field=i, label=fields[i]["label"], kind="choose", value=value)
        for i, value in chosen.items()
    ]
    return sorted(actions, key=lambda action: action.field)


def _code_actions(
    session: Session, app: Application, profile: Profile, data_dir: Path
) -> list[FillAction]:
    """What code fills in a form it read: the known actions until it is planned, then the plan's
    on the fields the page has, at their index there, an attach with its file's URL."""
    if app.fill_plan is None:
        return known_actions(session, app, profile, data_dir)
    at = _read_at(app)
    actions = [a | {"field": at[a["field"]]} for a in app.fill_plan if a["field"] in at]
    for action in actions:
        if action["kind"] == "attach":  # as copilot's status serves it (applai.apply.copilot)
            action["value"] = f"/api/applications/{app.id}/files/{action['value']}"
    return [FillAction.model_validate(action) for action in actions]


def _read_at(app: Application) -> dict[int, int]:
    """Each field to fill (Application.fields_to_fill) the page has, by its index in the read:
    a copy of a block the plan added after a section's last one is not in the page."""
    read, at = app.form_fields or [], dict[int, int]()
    for index, field in enumerate(app.fields_to_fill):
        if len(at) < len(read) and field == read[len(at)]:
            at[index] = len(at)
    return at


def _first_fill(app: Application) -> bool:
    """Whether a form code read waits for its first fill, planned."""
    planned = app.state == ApplicationState.ANSWERS_CHECKED and app.fill_plan is not None
    return planned and _code_read(app)


def code_fills(app: Application) -> bool:
    """Whether code still fills a form it read on its first fill: an action of the plan on a
    field the page has with no report yet. The form_filler waits (fill_agent_waiting)."""
    if not _first_fill(app):
        return False
    at, reported = _read_at(app), app.code_fill_reports or {}
    return any(str(at[a["field"]]) not in reported for a in app.fill_plan or [] if a["field"] in at)


def left_to_agent(app: Application) -> list[dict[str, Any]]:
    """The plan's actions the form_filler carries out: on the first fill of a form code read,
    those code reported not held and those on a field the page lacks; else every one."""
    plan, reported = app.fill_plan or [], app.code_fill_reports or {}
    if not _first_fill(app):
        return plan
    at = _read_at(app)
    return [a for a in plan if a["field"] not in at or reported.get(str(at[a["field"]])) != "held"]


def _filled_whole(app: Application) -> bool:
    """Whether code filled the whole form on its first fill: every action of the plan held, on
    a field the page has, and no choice field is left for the form_filler to pick."""
    fields, plan = app.fields_to_fill, app.fill_plan or []
    whole = not left_to_agent(app) and not choice_fields(fields, plan)
    return _first_fill(app) and fill_agent_waiting(app) and whole


def _filled(session: Session, app: Application, data_dir: Path) -> list[dict[str, Any]]:
    """The fields code filled, as the form_filler stores them (applai.form.form_filler): a text,
    the option a select or radio shows (a checkbox's as a list), the names of the files."""
    fields, filled = app.fields_to_fill, dict[int, dict[str, Any]]()
    lang = letter_language(session.get_one(Offer, app.offer_id), app)
    for action in app.fill_plan or []:
        i, value = action["field"], action["value"]
        entry = filled.setdefault(i, {"field": i, "value": None, "file": None, "unfilled": None})
        if action["kind"] == "attach":
            found = file_path(data_dir, app.id, value, lang)  # served, as the report says
            entry["file"] = [*(entry["file"] or []), found[1] if found else value]
        elif action["kind"] == "choose" and fields[i]["type"] in ("select", "radio"):
            entry["value"] = value[0]
        else:
            entry["value"] = value
    return sorted(filled.values(), key=lambda entry: entry["field"])


def form_filled(session: Session, application: Application) -> None:
    """Move an application whose form was just filled, by the form_filler or by code, in the
    caller's session: to filled; or, filled again, a form checked or validated back to reviewed,
    its ask ended and its old problems and send authorization dropped (ADR 0003). Counts the
    fill: Review keeps only the latest fill's result (applai.form.review_form). Raises
    TransitionError."""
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
