"""A dropdown that shows its choices only once opened (#1332): the form_reader and the form_filler
are told to open it, and what they return is stored, in the real app; the models are mocked."""

from pathlib import Path
from typing import Any

import pytest
from chrome_filling import (
    FILLED,
    ask_for_fills,
    checked_application,
    fill_client,
    opens_its_tab,
    plan_fill,
)
from chrome_reading import (
    NAME,
    Chrome,
    Field,
    add_application,
    chrome_app,
    form_read,
    get_application,
    read_now,
)
from chrome_reading import engine as engine  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from applai.agents import AgentResult, Usage
from applai.texts.capture import MAX_OPTIONS
from applai.texts.form_reader import OPEN_LISTS

pytestmark = pytest.mark.usefixtures("profile_with_cv")

USAGE = Usage(model="claude-sonnet-5-5", duration_ms=95000, cost_usd=0.61)
REVIEWED = AgentResult(output={"problems": []}, usage=USAGE)
# With its choices, or with none: a list that only answers as one types, or that did not open.
CHOICES = pytest.mark.parametrize("options", [["Bac+3", "Bac+5", "Doctorat"], []])


def _diploma(options: list[str], page: int) -> Field:
    field: Field = {"label": "Diplôme", "type": "select", "required": True}
    return {**field, "options": options, "page": page}


def _read(tmp_path: Path, engine: Engine, *fields: Field) -> tuple[Any, str]:
    """The application once the form_reader returned fields, and the prompt it was sent."""
    application_id = add_application(engine)
    backend = Chrome(form_read(*fields))
    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        read_now(client, application_id)
    [prompt] = [spec.system_prompt for spec in backend.specs if spec.name == "form_reader"]
    return get_application(engine, application_id), prompt


def _fill(tmp_path: Path, engine: Engine, *unread: Field) -> tuple[Any, str]:
    """The application once the form_filler met unread on later pages, and its prompt."""
    application_id = checked_application(engine)
    output = {"fields": FILLED, "error": None, "unread_fields": list(unread)}
    result = AgentResult(output=output, usage=USAGE)
    backend = Chrome(result, REVIEWED, during=opens_its_tab(engine))
    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
    [prompt] = [spec.system_prompt for spec in backend.specs if spec.name == "form_filler"]
    return get_application(engine, application_id), prompt


@CHOICES
def test_a_dropdown_the_reader_returns_is_stored_with_its_choices_or_none(
    tmp_path: Path, engine: Engine, options: list[str]
):
    diploma = _diploma(options, page=2)

    application, _ = _read(tmp_path, engine, NAME, diploma)

    # Read, then drafted: a form with no open question.
    assert (application.state, application.form_agent_error) == ("drafted", None)
    assert application.form_fields == [{**NAME, "page": 1}, diploma]


@CHOICES
def test_a_dropdown_the_filler_meets_later_is_stored_with_its_choices_or_none(
    tmp_path: Path, engine: Engine, options: list[str]
):
    diploma = _diploma(options, page=2)

    application, _ = _fill(tmp_path, engine, diploma)

    # Required, so its page joins the form and is drafted.
    assert (application.state, application.fill_error) == ("drafted", None)
    assert (application.form_fields[-1], application.unread_fields) == (diploma, [])


def test_both_agents_are_told_once_to_open_a_dropdown_and_to_choose_nothing(
    tmp_path: Path, engine: Engine
):
    _, reader = _read(tmp_path, engine, NAME)
    _, filler = _fill(tmp_path, engine)

    assert [prompt.count(OPEN_LISTS) for prompt in (reader, filler)] == [1, 1]
    rule = " ".join(OPEN_LISTS.split())
    for told in (
        "open it, read its choices, scrolling its list to the end, then close it with Escape",
        "Choose nothing in it",
        "Never leave a list open, even one that changed",
        "shows its choices only as one types",
        f"has more than {MAX_OPTIONS}",
        "its options is []",
        "Opening a list is neither typing, choosing, ticking nor filling",
    ):
        assert told in rule
    assert "Never type, choose or tick anything" in " ".join(reader.split())
    assert "in unread_fields and fill none of them, except a file field asking for the CV" in (
        " ".join(filler.split())
    )
