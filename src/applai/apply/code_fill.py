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
- wait, follow or agent: a created application whose read holds no form (no file field and no
  Workday apply page, or a sign-in page's password field) waits, then follows its form's URL
  step once, the tab locked (applai.apply.code_step); a Workday apply page read with no field
  waits up to 20 s after the click, or after that step, for Workday to draw them; else the
  form_reader reads that tab
  (applai.texts.form_reader), and a form the form_reader reads, or read, is answered agent.

Round two: once the form code read is planned (applai.form.filling), its actions are the plan's,
at their index in the fields to fill, a block the plan added included (the extension adds it to
the page), an attach carrying the URL that serves its file, as copilot's status gives it.

POST .../filled takes, per action of a form code read, held, option_missing or not_held, and
keeps each action's last report (code_fill_reports, by its page and its index among the page's
fields to fill: applai.form.fill_queue.page_keys; re-keyed as a plan is stored), merged under the
database's write lock with what an overlapping report kept: a field with no action, 422 and
nothing kept. A report whose label is not its field's (a fill answered before the plan added
blocks, posted after it) is dropped, and its action sent again. An action
reported is not sent again: one that does not hold is the form_filler's (ADR 0019). The report
that leaves no action of the plan unreported, every one held, with no choice field left to pick
(choices_left: the choice_picker picks them as the form is planned, applai.texts.choice_picker)
and no form_filler running, stores the fields as the form_filler stores them, moves the
application to filled (form_filled) and runs Review; no screenshot is kept: on
copilot the candidate sees the page. Else the form_filler fills, once code reported every
action of the plan, only what is left (applai.form.fill_queue.code_fills, left_to_agent): two
fillers never type in one tab.

A sign-in page (ADR 0020), on a created application or a form code read, no agent reading it, is
answered before the rest, and locks the tab, so the loop reads again at each page load: google
while the read offers « Sign in with Google » and the extension never clicked it; else sign_in,
the candidate signs in in the tab (copilot_sign_in_at, shown in the window until a read is not
one). POST .../google keeps the click, under the database's write lock, before the extension
makes it: a second one, 409, and the extension clicks nothing.

On Workday, code turns the pages up to « Review » (code_turns): once every action of the plan
held with no choice field left, the form_filler waits, and a post of a page showing no send
control is answered turn. A read that is no page stored, with no password field, then joins the
form as its next page (each field's page) and goes back to form_captured: Drafting drafts it
behind its own answers gate (applai.texts.drafting.gate_page), and the whole form is planned
again. The actions and reports are those of the form's last page, at their index among its
fields to fill; a page turned keeps its reports as they are; a read of an earlier page is
answered wait. A plan that failed is planned again at the next post,
answered done. A page showing a send control with nothing left is answered done, and the form
moves to filled, then is reviewed, at that post and not at a report.

An answer the candidate adjusts past drafted (applai.texts.adjust) is handed to the page by
refill, in the transaction that replaces it: the next post sends it again.

A profile or a workday.yaml applAI cannot read answers 500, and nothing is stored.
"""

from datetime import datetime, timedelta
from itertools import groupby
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from starlette.datastructures import State

from applai.apply import code_step
from applai.apply.by_hand import BY_HAND
from applai.apply.code_after import after_read
from applai.chrome.extension import BROWSER_PREFIX, LockedTab, record_extension_version
from applai.chrome.send_lock import LOCK_FAILED, TAB_LEFT, assign_tab
from applai.database import hold_write_lock
from applai.form.code_fields import FillAction, by_code, listed_fields
from applai.form.fill_files import file_path, letter_language
from applai.form.fill_queue import (
    FORM_FILLER,
    choices_left,
    code_fills_first,
    form_filled,
    left_to_agent,
    page_keys,
    waiting,
)
from applai.form.filling import flat_actions
from applai.form.workday import workday_rows
from applai.models import LOCAL_USER_ID, Application, DraftAnswer, Offer
from applai.models.base import utc
from applai.orchestrator import ENDED_STATES, Actor, ApplicationState, move
from applai.profile import Profile, ProfileError, load_profile
from applai.texts import form_reader
from applai.texts.capture import MAX_FIELDS, MAX_LABEL, FormField, on_workday
from applai.texts.drafting import AnswerStatus, DraftingError, last_page

router = APIRouter(prefix=BROWSER_PREFIX, dependencies=[Depends(record_extension_version)])
DRAW_WAIT = timedelta(
    seconds=20
)  # how long a Workday apply page, read with no field, is waited for


class PageRead(BaseModel):
    """The page the extension read in a copilot tab."""

    model_config = ConfigDict(extra="forbid")
    tab_id: int = Field(ge=0)
    url: str = Field(max_length=2000, pattern=r"^https?://[^/\s]+")
    fields: list[FormField] = Field(max_length=MAX_FIELDS)
    send: bool  # the page shows a send control
    google_sign_in: bool  # it offers « Sign in with Google »
    # Its first link outside any form labelled « Postuler » or « intéressé(e) », if any.
    apply_href: str | None = Field(None, max_length=2000, pattern=r"^https?://[^/\s]+")


class CodeFill(BaseModel):
    answer: Literal["fill", "agent", "wait", "done", "turn", "google", "sign_in", "follow"]
    actions: list[FillAction] = []
    url: str | None = None  # follow's


type Then = Literal["draft", "plan", "review"] | None  # what runs after a post


class ActionReport(BaseModel):
    """What the extension read back of one action: its value holds, the choice field offers
    none of its options, or another value is there."""

    model_config = ConfigDict(extra="forbid")
    field: int = Field(ge=0)
    label: str | None = Field(None, min_length=1, max_length=MAX_LABEL)  # its action's
    outcome: Literal["held", "option_missing", "not_held"]


class FilledReport(BaseModel):
    """What the extension read back after carrying out a fill's actions in a copilot tab."""

    model_config = ConfigDict(extra="forbid")
    tab_id: int = Field(ge=0)
    actions: list[ActionReport] = Field(max_length=MAX_FIELDS)


@router.post("/code-fills/{application_id}", response_model_exclude_none=True)
def code_fill(
    application_id: int, body: PageRead, request: Request, later: BackgroundTasks
) -> CodeFill:
    """What code does next in the copilot tab the extension read (this module's docstring)."""
    s = request.app.state
    if s.watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    reading = s.watch.runner.running().get(application_id) == form_reader.AGENT
    then: Then = None
    try:
        profile = load_profile(s.data_dir)
        with Session(s.engine) as session, session.begin():
            hold_write_lock(session)  # a second post reads what the first captured, or joined
            app = _copilot(session, application_id, body.tab_id)
            created = app.state == ApplicationState.CREATED
            url_step = (app.form_url, app.form_url_error)
            answer = CodeFill(answer="agent")
            if not reading and (created or app.code_read) and _signs_in(body):
                answer = _sign_in(app, body, utc(s.clock()))
            elif not reading and created and _holds_form(body):
                _capture(session, app, body)
                actions = known_actions(session, app, profile, s.data_dir)
                answer, then = CodeFill(answer="fill", actions=actions), "draft"
            elif not reading and created:
                answer = _step(session, app, body, utc(s.clock()))
            elif app.code_read:
                answer, then = _next(session, app, body, profile, s)
            signing = answer.answer == "sign_in"  # shown until a read is not a sign-in page
            app.copilot_sign_in_at = app.copilot_sign_in_at if signing else None
    except ProfileError as error:  # its message quotes no value of the profile
        raise HTTPException(500, str(error)) from None
    lost = answer.answer == "wait" and url_step == (None, None)  # the start's find_form, lost?
    first = ("look_up" if lost else answer.answer) if created and not reading else None
    after_read(s, later, application_id, then, first)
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
            if not app.code_read:
                raise HTTPException(
                    409, f"Application {application_id}'s form was not read by code."
                )
            fields = app.fields_to_fill
            keys = page_keys(fields)
            on = list(keys)  # the page code fills: a report's field is its place there
            acted = {a.field for a in _code_actions(session, app, profile, s.data_dir)}
            known = {n for n, i in enumerate(on) if i in acted}
            kept = [report for report in body.actions if not _stale(report, fields, on)]
            unknown = sorted({report.field for report in kept} - known)
            if unknown:
                raise HTTPException(422, f"No action fills field {unknown[0]}.")
            reports = {keys[on[report.field]]: report.outcome for report in kept}
            app.code_fill_reports = (app.code_fill_reports or {}) | reports
            filled = not filling and _filled_whole(app)
            if filled:
                app.filled_fields = _filled(session, app, s.data_dir)
                form_filled(session, app)
    except ProfileError as error:  # its message quotes no value of the profile
        raise HTTPException(500, str(error)) from None
    if filled:
        later.add_task(s.review, s.engine, s.data_dir, s.watch.runner, application_id, s.clock)


@router.post("/code-fills/{application_id}/google", status_code=204)
def google_clicked(application_id: int, body: LockedTab, request: Request) -> None:
    """Keep the extension's click on the page's Google control before it makes it, under the
    database's write lock: once per application, a second one 409."""
    s = request.app.state
    with Session(s.engine) as session, session.begin():
        hold_write_lock(session)  # an overlapping report reads this one's click
        app = _copilot(session, application_id, body.tab_id)
        if app.copilot_google_at is not None:
            raise HTTPException(409, f"Application {application_id}'s Google sign-in was clicked.")
        app.copilot_google_at = utc(s.clock())


def _stale(report: ActionReport, fields: list[dict[str, Any]], on: list[int]) -> bool:
    """Whether a report names a field on the page whose label is not its action's: a fill
    answered before the plan added blocks, posted after it. Nothing is kept for it; the next
    post sends its action again. A report with no label (an older extension) is not checked."""
    named = report.label is not None and report.field < len(on)
    return named and fields[on[report.field]]["label"] != report.label


def _signs_in(read: PageRead) -> bool:
    """Whether the read is a sign-in page: a Google control or a password field."""
    return read.google_sign_in or any(field.type == "password" for field in read.fields)


def _sign_in(app: Application, read: PageRead, now: datetime) -> CodeFill:
    """google while the page offers it and the extension never clicked it, else sign_in; the tab
    locked either way, so the loop reads again at each of its loads."""
    assign_tab(app, read.tab_id)
    if read.google_sign_in and app.copilot_google_at is None:
        return CodeFill(answer="google")
    app.copilot_sign_in_at = app.copilot_sign_in_at or now
    return CodeFill(answer="sign_in")


def _step(session: Session, app: Application, read: PageRead, now: datetime) -> CodeFill:
    """wait while the URL step runs, follow it once, the tab locked, else wait while a Workday
    apply page draws its fields, else agent (code_step)."""
    if code_step.waits(app):
        return CodeFill(answer="wait")
    url = code_step.step(session, app, read.url, read.apply_href, now)
    if url is not None:
        assign_tab(app, read.tab_id)
    if url is None and _draws(app, read, now):
        return CodeFill(answer="wait")
    return CodeFill(answer="agent" if url is None else "follow", url=url)


def _draws(app: Application, read: PageRead, now: datetime) -> bool:
    """Whether a Workday apply page with no field yet still draws them: up to DRAW_WAIT_S after
    the click, or after code followed the URL step (Workday draws 5-7 s after load)."""
    apply = on_workday(read.url) and "/apply" in urlsplit(read.url).path
    since = max(at for at in (app.copilot_at, app.copilot_step_at) if at is not None)
    return apply and not read.fields and now < since + DRAW_WAIT


def _next(
    session: Session, app: Application, read: PageRead, profile: Profile, state: State
) -> tuple[CodeFill, Then]:
    """What code does next on a form it read, and what runs after: Drafting on a page joined,
    the plan again after it failed, Review once a Workday form is filled at its last page."""
    if joined := _joins(app, read):
        _join(session, app, read)
    if _plan_failed(app):
        app.fill_error = None  # an overlapping post waits for this plan
        return CodeFill(answer="done"), "plan"
    answer = _left(session, app, profile, state.data_dir, read)
    done = answer.answer == "done" and read.send and app.fill_error is None
    filling = state.watch.runner.running().get(app.id) == FORM_FILLER
    if done and not filling and code_turns(app):
        app.filled_fields = _filled(session, app, state.data_dir)
        form_filled(session, app)
        return answer, "review"
    return answer, "draft" if joined else None


def _left(
    session: Session, app: Application, profile: Profile, data_dir: Path, read: PageRead
) -> CodeFill:
    """What is left for code on the page it fills: its actions with no report yet, at their
    index among the page's fields to fill (one that does not hold is the form_filler's, ADR
    0019); none, wait
    while Drafting or the plan runs, turn a Workday page code_turns that shows no send control.
    A read of an earlier page waits: the candidate turned back to it."""
    reported, keys = app.code_fill_reports or {}, page_keys(app.fields_to_fill)
    fields = app.form_fields or []
    if _stored_page(fields, read) not in (None, last_page(fields) or 1):
        return CodeFill(answer="wait")
    at = {i: n for n, i in enumerate(keys)}  # each field's place in the page
    actions = [
        action.model_copy(
            update={"field": at[action.field]}
            | ({} if action.dial is None else {"dial": at.get(action.dial)})
        )
        for action in _code_actions(session, app, profile, data_dir)
        if action.field in at and keys[action.field] not in reported
    ]
    if actions:
        return CodeFill(answer="fill", actions=actions)
    drafting = app.state == ApplicationState.FORM_CAPTURED and app.draft_error is None
    planning = app.state == ApplicationState.ANSWERS_CHECKED and app.fill_plan is None
    if drafting or (planning and app.fill_error is None):
        return CodeFill(answer="wait")
    return CodeFill(answer="turn" if code_turns(app) and not read.send else "done")


def code_turns(app: Application) -> bool:
    """Whether code turns the pages of a Workday form it read: every action of its first fill's
    plan held, and no choice field left; the form_filler waits (applai.form.form_filler)."""
    return on_workday(app.form_url or "") and _whole(app)


def _joins(app: Application, read: PageRead) -> bool:
    """Whether a read joins a Workday form code turns as its next page: it holds a form, and its
    fields are no page stored."""
    fields = app.form_fields or []
    return code_turns(app) and _holds_form(read) and _stored_page(fields, read) is None


def _join(session: Session, app: Application, read: PageRead) -> None:
    """Store the read as the form's next page, each field with its page, in the caller's session,
    and move the application back to form_captured: Drafting drafts that page behind its own
    answers gate (applai.texts.drafting.gate_page), then the whole form is planned again."""
    fields = app.form_fields or []
    page = (last_page(fields) or 1) + 1
    stored = [field | {"page": field.get("page", 1)} for field in fields]
    read_fields = [field.model_dump(exclude_none=True) | {"page": page} for field in read.fields]
    app.form_fields = stored + read_fields
    app.fill_plan = app.fill_fields = None  # planned again after the page's gate
    move(session, app, ApplicationState.FORM_CAPTURED, Actor.FORM_CAPTURE)


def _plan_failed(app: Application) -> bool:
    """Whether a Workday form code read waits for a plan that failed: it is planned again."""
    failed = app.fill_error not in (None, LOCK_FAILED, TAB_LEFT) and app.fill_plan is None
    checked = app.state == ApplicationState.ANSWERS_CHECKED
    return checked and failed and on_workday(app.form_url or "")


def _stored_page(fields: list[dict[str, Any]], read: PageRead) -> int | None:
    """The page stored whose fields are the read's (1 for a form read at once), if any."""
    dumped = [field.model_dump(exclude_none=True) for field in read.fields]
    for page, on in groupby(fields, key=lambda field: field.get("page", 1)):
        if [{k: v for k, v in field.items() if k != "page"} for field in on] == dumped:
            return page
    return None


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
    found none, or once code followed its step (applai.apply.code_step)."""
    app.form_fields = [field.model_dump(exclude_none=True) for field in read.fields]
    app.form_url = read.url if app.copilot_step_at else app.form_url or read.url
    app.form_url_error = app.form_agent_error = app.form_agent_reason = None
    app.code_fill_reports = dict()  # marks the form code read
    assign_tab(app, read.tab_id)
    move(session, app, ApplicationState.FORM_CAPTURED, Actor.FORM_CAPTURE)


def known_actions(
    session: Session, app: Application, profile: Profile, data_dir: Path
) -> list[FillAction]:
    """What code fills in the captured form with no answer and no file, as plan_fill plans it
    (applai.form.code_fields): identity, links, phone, and on Workday the rows of workday.yaml
    outside sections. Raises ProfileError for a workday.yaml applAI cannot read."""
    fields = app.form_fields or []
    offer = session.get_one(Offer, app.offer_id)
    rows = workday_rows(data_dir) if on_workday(app.form_url or offer.url) else None
    chosen = listed_fields(fields, rows) if rows else {}
    text = (offer.title, offer.description, offer.contract)
    flat = flat_actions(fields, data_dir, profile, text, app.copilot_language)
    actions = [a for a in by_code(fields, {}, profile, False) if a.field not in chosen]
    actions += [
        FillAction(field=i, label=fields[i]["label"], kind="choose", value=value)
        for i, value in chosen.items()
    ] + flat
    return sorted(actions, key=lambda action: action.field)


def _code_actions(
    session: Session, app: Application, profile: Profile, data_dir: Path
) -> list[FillAction]:
    """What code fills in a form it read, at their index in its fields to fill: the known
    actions until it is planned, then the plan's, a block it added included (the extension adds
    it to the page), an attach with its file's URL."""
    if app.fill_plan is None:
        return known_actions(session, app, profile, data_dir)
    actions = [dict(action) for action in app.fill_plan]
    for action in actions:
        if action["kind"] == "attach":  # as copilot's status serves it (applai.apply.copilot)
            action["value"] = f"/api/applications/{app.id}/files/{action['value']}"
    return [FillAction.model_validate(action) for action in actions]


def _filled_whole(app: Application) -> bool:
    """Whether a report leaves the form filled whole by code, for the form_filler to wait for
    (never on Workday, filled at its last page's post: code_turns)."""
    return waiting(app) and _whole(app)


def _whole(app: Application) -> bool:
    """Whether code filled the whole form on its first fill: every action of the plan on its
    last page held, and no choice field is left for the form_filler to pick."""
    whole = not left_to_agent(app) and not choices_left(app)
    return code_fills_first(app) and whole


def refill(session: Session, app: Application, answer: DraftAnswer) -> None:
    """Hand the page an answer adjusted on a copilot application past drafted: accepted, as
    copilot's gate accepts it, its field's fill action takes the new text, its report goes, so
    the next post sends it, and filled_fields says it, for the send's comparison. Takes the
    database's write lock, then reads the application again: a report kept meanwhile stays.
    Raises DraftingError once it is sent or dropped, while the fill is planned (the plan would
    keep the old text), and for a text no text field takes (none, a letter attached as a file):
    the answer keeps its text."""
    early = (ApplicationState.CREATED, ApplicationState.FORM_CAPTURED, ApplicationState.DRAFTED)
    if app.by_hand_at is not None or app.state in early:
        return
    hold_write_lock(session)
    session.refresh(app)
    if app.state in ENDED_STATES:  # sent or dropped while it was drafted again
        raise DraftingError(f"Application {app.id} is {app.state}: its texts are closed.")
    if not app.code_read:  # read by the form_reader: the page never gets the text
        raise DraftingError(f"Application {app.id}'s form was not read by code: adjust it by hand.")
    text, fields = answer.edited_text or answer.text, app.fields_to_fill
    at = {read: index for index, read in app.read_at.items()}.get(answer.field_index)
    if app.fill_plan is None and app.fill_error is None:
        raise DraftingError(f"Application {app.id}'s fill is being planned: adjust it after.")
    if at is None or not text or fields[at]["type"] not in ("text", "number", "textarea"):
        raise DraftingError(f"Answer {answer.id} has no text a field takes: it keeps its text.")
    answer.status = AnswerStatus.ACCEPTED
    action = {"field": at, "label": fields[at]["label"], "kind": "fill", "value": text}
    if app.fill_plan is not None:
        plan = [a for a in app.fill_plan if a["field"] != at]
        app.fill_plan = sorted([*plan, action], key=lambda a: a["field"])
    if app.code_fill_reports is not None:  # its report is under its index in the fields to fill
        reports, key = app.code_fill_reports.items(), page_keys(fields).get(at)
        app.code_fill_reports = {k: v for k, v in reports if k != key}
    if app.filled_fields is not None:
        app.filled_fields = [
            e | {"value": text} if e["field"] == at else e for e in app.filled_fields
        ]


def _filled(session: Session, app: Application, data_dir: Path) -> list[dict[str, Any]]:
    """The fields code filled, as the form_filler stores them (applai.form.form_filler): a text,
    the option a select or radio shows (a checkbox's, or several rows, as a list), the files."""
    fields, filled = app.fields_to_fill, dict[int, dict[str, Any]]()
    lang = letter_language(session.get_one(Offer, app.offer_id), app)
    for action in app.fill_plan or []:
        i, value = action["field"], action["value"]
        entry = filled.setdefault(i, {"field": i, "value": None, "file": None, "unfilled": None})
        if action["kind"] == "attach":
            found = file_path(data_dir, app.id, value, lang)  # served, as the report says
            entry["file"] = [*(entry["file"] or []), found[1] if found else value]
        elif action["kind"] == "choose" and fields[i]["type"] in ("select", "radio"):
            entry["value"] = value[0] if len(value) == 1 else value  # a list of rows: each one
        else:
            entry["value"] = value
    return sorted(filled.values(), key=lambda entry: entry["field"])
