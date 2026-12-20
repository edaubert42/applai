"""What runs once a code fill's answer is kept (applai.apply.code_fill): Drafting, the plan or
Review; on a created application no agent reads, the form_reader, or its form's URL step looked
up again (#1090)."""

from typing import Any

from fastapi import BackgroundTasks

from applai.form.filling import plan_in_background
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
