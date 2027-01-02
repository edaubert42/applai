"""Drafting for a text box with a character limit: any letter within the room it is given is
drafted, however small the box, its greeting and sign-off left out where they would take over half
of it. In the real app on a real database; the models are mocked."""

import json
from pathlib import Path
from typing import Any

import pytest
from answer_rewriting import lettered, paragraph, redrafted, rewrite_answer, stored_answer
from chrome_reading import Chrome, get_application
from code_filling import (
    FORM,
    PLANNED,
    code_fill_client,
    planned_application,
    post_form,
    read_field,
    start_code_fill,
)
from code_filling import engine as engine  # fixture
from generated_letters import judge_result
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, FakeBackend, Usage
from applai.models import DraftAnswer

SMALL = "Northwind m'attire : j'y ferais vos prévisions."  # 7 words
FORMAL_END = "Je vous prie d'agréer, Madame, Monsieur, mes salutations distinguées."


def _result(**output: Any) -> AgentResult:
    return AgentResult(output=output, usage=Usage(model="claude-opus-5-5"))


def _drafted(tmp_path: Path, engine: Engine, backend: FakeBackend, label: str, limit: int) -> Any:
    """What Drafting was sent, the texts stored and the application, for a form with that box."""
    box = {**read_field(label, "textarea"), "max_chars": limit}
    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        post_form(client, aid, [*FORM[:5], box])
    with Session(engine) as session:
        texts = list(session.scalars(select(DraftAnswer.text)))
    return json.loads(backend.specs[0].input), texts, get_application(engine, aid)


@pytest.mark.parametrize("label", ["Message au recruteur", "Lettre de motivation"])
@pytest.mark.parametrize(("limit", "ends"), [(60, False), (200, False), (300, True), (2000, True)])
def test_a_letter_of_any_length_within_the_limit_given_is_drafted(
    tmp_path: Path, engine: Engine, label: str, limit: int, ends: bool
):
    letter = [[{"text": SMALL, "facts": ["F1"]}]]
    drafted = _result(answers={}, formal=True, cover_letter=letter)
    backend = Chrome(drafted, judge_result(True))

    sent, texts, app = _drafted(tmp_path, engine, backend, label, limit)

    around = ("Madame, Monsieur,\n\n", f"\n\n{FORMAL_END}\nJeanne Dupont") if ends else ("", "")
    assert (app.state, app.draft_error) == ("answers_checked", None)
    assert texts == [SMALL.join(around)]
    # a body that long fits, to the character
    assert sent["cover_letter"]["max_chars"] == limit - len("".join(around))


@pytest.mark.parametrize("limit", [200, 1349, 1350, 2249])
def test_a_passage_of_a_letter_drafted_in_a_small_box_is_written_again_whatever_its_length(
    tmp_path: Path, engine: Engine, limit: int
):
    letter = [[{"text": SMALL, "facts": ["F1"]}]]
    drafted = _result(answers={}, formal=False, cover_letter=letter)
    backend = Chrome(drafted, judge_result(True), *redrafted(5, "Northwind livre à l'heure."))
    box = {**read_field("Lettre de motivation", "textarea"), "max_chars": limit}

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        post_form(client, aid, [*FORM[:5], box])
        before = stored_answer(engine, aid, 5).text
        done = rewrite_answer(client, aid, 5, SMALL, "plus court", only_passage=True)

    assert (done.status_code, get_application(engine, aid).draft_error) == (200, None), done.text
    after = before.replace(SMALL, "Northwind livre à l'heure.")
    assert SMALL in before and stored_answer(engine, aid, 5).text == after


def test_a_passage_of_a_letter_in_a_box_with_room_for_a_full_one_leaves_it_3_paragraphs(
    tmp_path: Path, engine: Engine
):
    passage = "\n\n".join(" ".join(paragraph(n)) for n in (2, 3))
    backend = Chrome(*lettered(), *redrafted(7, "Northwind livre à l'heure."))
    box = {**read_field("Lettre de motivation", "textarea"), "max_chars": 2250}

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, [*PLANNED, box])
        before = stored_answer(engine, aid, 7).text
        refused = rewrite_answer(client, aid, 7, passage, "plus court", only_passage=True)

    assert (refused.status_code, stored_answer(engine, aid, 7).text) == (502, before)
    assert "2 paragraphs, not 3 to 4" in (get_application(engine, aid).draft_error or "")


@pytest.mark.parametrize("over", [0, 1])
@pytest.mark.parametrize(("limit", "ends"), [(50, False), (100, True)])
def test_a_message_is_given_the_room_its_greeting_and_closing_line_leave(
    tmp_path: Path, engine: Engine, limit: int, ends: bool, over: int
):
    around = ("Bonjour,\n\n", "\n\nCordialement,\nJeanne Dupont") if ends else ("", "")
    room = limit - len("".join(around))
    body = "x" * (room + over)
    answers = {"5": [{"text": body, "facts": ["F3"]}]}
    backend = Chrome(_result(answers=answers), judge_result(True))

    label = "Message : pourquoi nous ?"  # a question: no letter takes it
    sent, texts, app = _drafted(tmp_path, engine, backend, label, limit)

    assert sent["questions"][0]["max_chars"] == room
    if over:
        assert (app.state, texts) == ("form_captured", [])
        assert f"{limit + 1} characters, more than {limit}" in (app.draft_error or "")
    else:
        assert (app.state, texts) == ("answers_checked", [body.join(around)])
