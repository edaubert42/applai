"""Filling in the public demo, without the extension: a visitor has none (ADR 0007).

Each demo application's form is demo/forms/application.html.j2 rendered on the offer's company's
fictional careers page, with its own fields: its questions as textareas, the cover letter as a
file when the offer asks for one, then the identity fields, after the
questions so Drafting's recorded inputs stay the same. The demo serves it at
/demo/forms/{application_id}, its form_url; its submit button does nothing.

demo/fills/<key>.json holds each field's state of a recorded fill and <key>.png its screenshot;
the key is the SHA-256 of the fill plan. applai demo record writes none: the recordings are kept
as they are. In the demo, once a fill is planned, its recording is replayed: the application
moves to filled and Review runs, as after the agent's fill. A plan with no recording keeps
no_recording as its fill_error, for a retry. Nothing is sent.

A search in the demo (demo_scan) goes through the mailbox, the sites its offers came from and
Triage, as a real one would, but reaches no network and finds nothing new.
"""

import hashlib
import json
import threading
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentRunner
from applai.bench.drafting import OfferCase, case_fields
from applai.bench.triage import DEMO_DIR
from applai.form.browser import MAX_TEXT
from applai.form.filling import plan_in_background
from applai.form.review_form import SCREENSHOT, review_in_background
from applai.models import LOCAL_USER_ID, Application, Offer
from applai.orchestrator import Actor, ApplicationState, move
from applai.pipeline.drafting import draft_in_background
from applai.pipeline.scan import Found
from applai.texts.capture import MAX_LABEL
from applai.watch.linkedin import Progress
from applai.watch.scan import Clock, ServiceReport

FORMS = DEMO_DIR.parent / "forms"
FILLS = DEMO_DIR.parent / "fills"
SOURCES = ("alert_linkedin", "alert_wttj", "alert_hellowork", "alert_jobteaser")  # demo offers'
SCAN_STEP_S = 1.5  # how long a demo search stays on each service, so a visitor sees it go


def demo_scan(_: Progress, report: ServiceReport, cancel: threading.Event) -> Found:
    """A search that shows each service it would use in turn, and finds nothing new."""
    for service in ("mailbox", *SOURCES, "triage"):
        report(service)
        if cancel.wait(SCAN_STEP_S):
            break
    return Found()


_Text = Annotated[str, Field(max_length=MAX_TEXT)]


class FieldFilled(BaseModel):
    """One field of a recorded fill: its value, the file attached, or why not filled."""

    model_config = ConfigDict(extra="forbid")

    field: int = Field(ge=0)
    value: _Text | list[_Text] | None = None
    file: str | None = Field(None, max_length=MAX_LABEL)
    unfilled: str | None = Field(None, max_length=MAX_LABEL)


NO_RECORDING = "no_recording"  # the fill_error of a plan the demo has no fill of
_IDENTITY = [("Prénom", "text"), ("Nom", "text"), ("E-mail", "email"), ("Téléphone", "phone")]
_STATES = TypeAdapter(list[FieldFilled])
type Plan = list[dict[str, Any]]

router = APIRouter()


def demo_fields(case: OfferCase) -> list[dict[str, Any]]:
    """A demo offer's form: its questions, its cover letter as a file, then identity fields."""
    fields = case_fields(case)
    if case.cover_letter:
        fields[-1]["type"] = "file"
    return fields + [{"label": label, "type": kind, "required": True, "options": []}
                     for label, kind in _IDENTITY]  # fmt: skip


def form_html(fields: list[dict[str, Any]], offer: Offer) -> str:
    """The form as the offer's company would serve it on its careers site."""
    environment = Environment(loader=FileSystemLoader(FORMS), autoescape=True)
    return environment.get_template("application.html.j2").render(fields=fields, offer=offer)


def fill_key(plan: Plan) -> str:
    """What a recorded fill is found by: the SHA-256 of its plan."""
    return hashlib.sha256(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@router.get("/demo/forms/{application_id}", response_class=HTMLResponse)
def form(application_id: int, request: Request) -> str:
    """The demo application's form, to fill by hand: nothing is sent from it."""
    with Session(request.app.state.engine) as session:
        application = session.get(Application, application_id)
        if application is None or application.user_id != LOCAL_USER_ID:
            raise HTTPException(404, "no such application")
        return form_html(
            application.form_fields or [], session.get_one(Offer, application.offer_id)
        )


def fill_in_background(
    engine: Engine, data_dir: Path, runner: AgentRunner, application_id: int, clock: Clock
) -> None:
    """Plan the application's fill, then replay its recorded fill and review it."""
    plan_in_background(engine, data_dir, runner, application_id, clock)
    replay_fill(engine, data_dir, runner, application_id, clock)


def replay_fill(
    engine: Engine, data_dir: Path, runner: AgentRunner, application_id: int, clock: Clock
) -> None:
    """Replay the recorded fill of an application whose fill is planned, then review it."""
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, application_id)
        if application.state != ApplicationState.ANSWERS_CHECKED or application.fill_plan is None:
            return  # not planned: its fill_error says why
        recorded = FILLS / fill_key(application.fill_plan)
        try:
            states = _STATES.validate_json(recorded.with_suffix(".json").read_bytes())
            screenshot = recorded.with_suffix(".png").read_bytes()
        except (OSError, ValidationError):
            application.fill_error = NO_RECORDING
            return
        application.filled_fields = [state.model_dump() for state in states]
        directory = data_dir / "applications" / str(application_id)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / SCREENSHOT).write_bytes(screenshot)
        move(session, application, ApplicationState.FILLED, Actor.FILLING)
    review_in_background(engine, data_dir, runner, application_id, clock, draft_in_background)
