"""Code fill, round one (ADR 0019): the form the extension reads in a copilot tab is captured, and
the fields code knows without a model are planned.

POST /api/browser/code-fills/{id} takes the page the extension read in the application's copilot
tab (another tab: 409), its fields as readForm gives them within FormField's limits (else 422,
nothing stored). The extension's origin only reaches it (applai.app.SameOriginWrites). It answers:

- agent: a created application whose read holds no form (no file field and no Workday apply
  page, or a sign-in page's password field), and the form_reader reads that tab once the form's
  URL step ends, as copilot's start did (applai.texts.form_reader); and a form the form_reader
  reads, or read.
- fill: a created application whose read holds a form is captured from it, as the form_reader
  stores its read, under the database's write lock (two posts capture once); Drafting starts in
  the background and the tab becomes the application's lock. The actions are those code knows
  with no answer and no file (known_actions); one reported is never sent again in this round.
- wait: Drafting or the plan still runs; done: nothing is left for code.

POST .../filled keeps each action's report (held, option_missing, not_held), merged under the
write lock with those another report kept; a field with no known action is refused, 422. The
read's send is not used yet; google_sign_in is kept for the sign-in (#1043). A profile or a
workday.yaml applAI cannot read answers 500, and nothing is stored.
"""

from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from applai.apply.by_hand import BY_HAND
from applai.database import hold_write_lock
from applai.form.browser import LOCK_FAILED, TAB_LEFT, record_extension_version, utc
from applai.form.filling import FillAction, by_code, listed_fields
from applai.form.workday import workday_rows
from applai.models import LOCAL_USER_ID, Application, Offer
from applai.orchestrator import Actor, ApplicationState, move
from applai.profile import Profile, ProfileError, load_profile
from applai.texts import form_reader
from applai.texts.capture import MAX_FIELDS, FormField, find_form, on_workday

router = APIRouter(prefix="/api/browser", dependencies=[Depends(record_extension_version)])
# The states of a captured form before it is filled: Drafting, the answers gate, the plan.
_PLANNED = (
    ApplicationState.FORM_CAPTURED,
    ApplicationState.DRAFTED,
    ApplicationState.ANSWERS_CHECKED,
)


class PageRead(BaseModel):
    """The page the extension read in a copilot tab."""

    model_config = ConfigDict(extra="forbid")
    tab_id: int = Field(ge=0)
    url: str = Field(max_length=2000, pattern=r"^https?://[^/\s]+")
    fields: list[FormField] = Field(max_length=MAX_FIELDS)
    send: bool  # the page shows a send control
    google_sign_in: bool  # it offers « Sign in with Google »


class Report(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: int = Field(ge=0)
    outcome: Literal["held", "option_missing", "not_held"]


class Reported(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tab_id: int = Field(ge=0)
    actions: list[Report] = Field(max_length=MAX_FIELDS)


class CodeFill(BaseModel):
    answer: Literal["fill", "agent", "wait", "done"]
    actions: list[FillAction] = []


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
            app.google_sign_in = body.google_sign_in
            created = app.state == ApplicationState.CREATED
            url_step = (app.form_url, app.form_url_error)
            answer = CodeFill(answer="agent")
            if not reading and (app.code_read_at is not None or (created and _holds_form(body))):
                if created:
                    _capture(session, app, body, utc(s.clock()))
                answer = _answer(session, app, profile, s.data_dir)
    except ProfileError as error:  # its message quotes no value of the profile
        raise HTTPException(500, str(error)) from None
    if created and answer.answer != "agent":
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
def code_filled(application_id: int, body: Reported, request: Request) -> None:
    """Keep what the extension reports of the actions it carried out (this module's docstring)."""
    s = request.app.state
    try:
        profile = load_profile(s.data_dir)
        with Session(s.engine) as session, session.begin():
            hold_write_lock(session)  # merged with a report kept meanwhile, never written over
            app = _copilot(session, application_id, body.tab_id)
            if app.code_read_at is None or app.state not in _PLANNED:
                raise HTTPException(409, f"Application {application_id} has no form code fills.")
            known = {action.field for action in known_actions(session, app, profile, s.data_dir)}
            if unknown := sorted({report.field for report in body.actions} - known):
                raise HTTPException(
                    422, f"No action of application {application_id} fills fields {unknown}."
                )
            reports = {str(report.field): report.outcome for report in body.actions}
            app.code_reports = {**(app.code_reports or {}), **reports}
    except ProfileError as error:  # its message quotes no value of the profile
        raise HTTPException(500, str(error)) from None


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


def _capture(session: Session, app: Application, read: PageRead, now: datetime) -> None:
    """Store the read as the form_reader stores its own, and lock the tab, in the caller's
    session. The form's URL is the tab's when the start's find_form found none yet."""
    app.form_fields = [field.model_dump(exclude_none=True) for field in read.fields]
    app.form_url = app.form_url or read.url
    app.form_url_error = app.form_agent_error = app.form_agent_reason = None
    app.code_read_at = now
    if app.lock_tab != read.tab_id:
        app.lock_tab, app.lock_set_at = read.tab_id, None
    if app.fill_error in (LOCK_FAILED, TAB_LEFT):  # as the next agent's tab clears it
        app.fill_error = None
    move(session, app, ApplicationState.FORM_CAPTURED, Actor.FORM_CAPTURE)


def _answer(session: Session, app: Application, profile: Profile, data_dir: Path) -> CodeFill:
    """The known actions not reported yet; else whether Drafting or the plan still runs."""
    if app.state not in _PLANNED:
        return CodeFill(answer="done")
    reported = app.code_reports or {}
    actions = known_actions(session, app, profile, data_dir)
    if left := [action for action in actions if str(action.field) not in reported]:
        return CodeFill(answer="fill", actions=left)
    drafting = app.state == ApplicationState.FORM_CAPTURED and app.draft_error is None
    planning = app.state == ApplicationState.ANSWERS_CHECKED and app.fill_plan is None
    return CodeFill(answer="wait" if drafting or (planning and not app.fill_error) else "done")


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
