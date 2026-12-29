"""What runs once a code fill's answer is kept (applai.apply.code_fill): Drafting, the plan or
Review; on a created application no agent reads, the form_reader, or its form's URL step looked
up again (#1090). And, of a form code filled whole, the fields it filled (filled_fields)."""

from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks
from sqlalchemy.orm import Session

from applai.form.fill_files import file_path, letter_language
from applai.form.fill_queue import option_missing
from applai.form.filling import plan_in_background
from applai.models import Application, Offer
from applai.texts import form_reader
from applai.texts.capture import find_form


def after_read(
    s: Any,
    later: BackgroundTasks,
    application_id: int,
    then: str | None,
    first: str | None,
) -> None:
    """What runs once the answer is kept: Drafting, the plan or Review; on a created application
    read by no agent (first), the form_reader after agent, or after a wait on no URL step its
    find_form again, once per server process: a restart may have lost the start's.
    shortcut: kept in memory; a database column if applAI ever runs several processes."""
    after = {"plan": plan_in_background, "review": s.review}
    if then == "draft":
        later.add_task(s.draft, s.engine, s.data_dir, s.watch.runner, application_id)
    elif then is not None:
        later.add_task(after[then], s.engine, s.data_dir, s.watch.runner, application_id, s.clock)
    elif first == "agent" and s.address is not None:
        reader = (s.engine, s.data_dir, s.watch.runner, application_id, s.address, s.clock, s.draft)
        later.add_task(form_reader.read_in_chrome, *reader)
    elif first == "look_up":
        looked_up: set[int] = s.__dict__.setdefault("url_steps_looked_up", set())
        if application_id not in looked_up:
            looked_up.add(application_id)
            later.add_task(find_form, s.engine, application_id, s.watch.http)


def filled_fields(session: Session, app: Application, data_dir: Path) -> list[dict[str, Any]]:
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
    gone = {a["field"]: {"value": None, "unfilled": "option_missing"} for a in option_missing(app)}
    return sorted((e | gone.get(e["field"], {}) for e in filled.values()), key=lambda e: e["field"])
