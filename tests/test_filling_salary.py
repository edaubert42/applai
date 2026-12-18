"""Filling: a salary field that only takes a number gets a figure, inside the offer's range."""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from demo_profile import profile_without_cv_sources
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_filling import (  # type: ignore[import-not-found]
    EXTENSION_ID,
    NOON,
    _application,  # pyright: ignore[reportPrivateUsage]
    _client,  # pyright: ignore[reportPrivateUsage]
    _field,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _planned,  # pyright: ignore[reportPrivateUsage]
)
from test_review import CARD  # type: ignore[import-not-found]
from test_review_form import (  # type: ignore[import-not-found]
    CLEAN_FILLED,
    FIELDS,
    _ok,  # pyright: ignore[reportPrivateUsage]
)
from test_review_form import (  # type: ignore[import-not-found]
    _application as _filled,  # pyright: ignore[reportPrivateUsage]
)

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.form.filling import plan_fill
from applai.form.review_form import review_form
from applai.models import AgentRun, Application, DraftAnswer, Triage
from applai.profile import load_profile
from applai.texts.correct import AnswerDecision, AnswerRequest, check_answers, decide
from applai.texts.drafting import draft_application

FIRST_NAME = _field("Prénom", "text")
SALARY = _field("What are your salary expectations for this role?", "number")
SENTENCE = "Around €55-60k gross per year, open to discussion."


def _profile(data_dir: Path, minimum: int = 52000, announced: int | None = 55000) -> None:
    """The fictional candidate's profile, with a salary base answer and the salary given."""
    profile = yaml.safe_load(profile_without_cv_sources())
    profile["base_answers"]["salary_expectation"] = {"fr": "Autour de 55 k€.", "en": SENTENCE}
    profile["targets"]["salary"] = {"minimum": minimum, "currency": "EUR"} | (
        {} if announced is None else {"announced": announced}
    )
    text = yaml.safe_dump(profile, allow_unicode=True, sort_keys=False)
    (data_dir / "profile.yaml").write_text(text, encoding="utf-8")


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    return tmp_path


def _plan(
    data_dir: Path, engine: Engine, offer: dict[str, Any], card: bool = False, tag: Any = None
) -> dict[int, tuple[str, Any]]:
    """The fill plan of a checked form asking the first name and the salary as a number; with
    card, the offer has a Triage card whose salary tag is tag."""
    application_id = _application(engine, [FIRST_NAME, SALARY], offer_values=offer)
    if card:
        with Session(engine) as session, session.begin():
            application = session.get_one(Application, application_id)
            run = session.scalars(
                select(AgentRun).where(AgentRun.application_id == application_id)
            ).one()
            values = {**CARD, "tags": {**CARD["tags"], "salary": tag}, "score": 80}
            session.add(
                Triage(user_id=1, offer_id=application.offer_id, agent_run_id=run.id, **values)
            )
    with _client(data_dir) as client:
        assert client.post(f"/api/applications/{application_id}/fill").status_code == 202
    assert _get(engine, application_id).fill_error is None
    return _planned(engine, application_id)


@pytest.mark.parametrize(
    ("offer", "card", "tag"),
    [
        ({"description": None}, False, None),  # no card
        ({"description": "Pipelines Python à Lyon."}, True, None),  # a null tag
        (
            {"salary": "3 000 - 4 000 € brut par mois"},
            True,
            {"text": "Non précisé", "verdict": "?"},
        ),
    ],
)
def test_a_number_field_asking_the_salary_gets_the_announced_figure_with_no_range_in_the_offer(
    data_dir: Path, engine: Engine, offer: dict[str, Any], card: bool, tag: Any
):
    _profile(data_dir)

    assert _plan(data_dir, engine, offer, card, tag) == {
        0: ("fill", "Jeanne"),
        1: ("fill", "55000"),
    }


def test_a_range_written_only_in_the_description_is_not_read(data_dir: Path, engine: Engine):
    _profile(data_dir, minimum=52000, announced=60000)
    offer = {
        "description": "Salaire : 40 000 € - 50 000 € brut annuel. Prime de 10 000 à 15 000 €."
    }

    assert _plan(data_dir, engine, offer, card=True) == {
        0: ("fill", "Jeanne"),
        1: ("fill", "60000"),  # announced: not 50000, nor the bonus's 15000
    }


@pytest.mark.parametrize(
    ("offer", "figure"),
    [
        ({"description": "Pipelines Python à Lyon."}, "50000"),  # a range in the tag only
        ({"salary": "Selon profil"}, "50000"),  # the offer's salary gives no range
        ({"salary": "45 000 - 48 000 €"}, "48000"),  # the offer's salary wins
    ],
)
def test_the_triage_card_s_salary_tag_gives_the_range_when_the_offer_s_salary_does_not(
    data_dir: Path, engine: Engine, offer: dict[str, Any], figure: str
):
    _profile(data_dir, minimum=52000, announced=60000)
    tag = {"text": "40 000 - 50 000 € brut annuel", "verdict": "-"}

    assert _plan(data_dir, engine, offer, card=True, tag=tag) == {
        0: ("fill", "Jeanne"),
        1: ("fill", figure),
    }


def test_without_an_announced_figure_the_number_field_stays_empty_and_review_blocks_it(
    data_dir: Path, engine: Engine
):
    _profile(data_dir, announced=None)

    planned = _plan(data_dir, engine, {"description": "Pipelines Python à Lyon."})

    assert planned == {0: ("fill", "Jeanne")}  # nothing guessed for the salary
    fields = [*FIELDS[:3], SALARY]
    filled = [*CLEAN_FILLED[:3], {"field": 3, "value": ""}]
    application_id = _filled(engine, fields=fields, filled=filled)
    runner, profile = AgentRunner(FakeBackend([_ok([])])), load_profile(data_dir)
    problems = review_form(runner, engine, data_dir, application_id, profile, lambda: NOON)
    assert ("blocking", SALARY["label"], "required_empty") in [
        (p.severity, p.field, p.message) for p in problems
    ]


@pytest.mark.parametrize(
    ("offer", "minimum", "figure"),
    [
        ({"salary": "Salaire : 40 000 € - 50 000 € brut annuel."}, 52000, "50000"),
        ({"salary": "Salary: 40,000\N{EN DASH}50,000 € per year."}, 45000, "45000"),
        ({"salary": "Rémunération : entre 40 et 50 K€ selon profil."}, 35000, "50000"),
        ({"salary": "Package 40k-50k€ + RTT"}, 52000, "50000"),
        ({"salary": "€40,000 - €50,000 a year"}, 45000, "45000"),
        ({"salary": "40 000 - 50 000 EUR", "description": "Pipelines."}, 40000, "40000"),
    ],
)
def test_a_yearly_range_in_the_offer_gives_the_minimum_inside_it_else_its_top(
    data_dir: Path, engine: Engine, offer: dict[str, Any], minimum: int, figure: str
):
    _profile(data_dir, minimum=minimum, announced=60000)  # outside the range: not used

    assert _plan(data_dir, engine, offer) == {0: ("fill", "Jeanne"), 1: ("fill", figure)}


def test_a_text_field_asking_the_salary_keeps_the_base_answer_s_sentence(
    data_dir: Path, engine: Engine
):
    _profile(data_dir)
    profile = load_profile(data_dir)
    text = _field("What are your salary expectations?", "text")
    offer = {"salary": "Salaire : 40 000 € - 50 000 € brut annuel."}
    application_id = _application(engine, [text, SALARY], state="form_captured", offer_values=offer)
    draft_application(AgentRunner(FakeBackend([])), engine, application_id, profile)
    with Session(engine) as session, session.begin():
        [answer] = session.scalars(select(DraftAnswer))  # none for the number field
        decide(session, 1, application_id, answer.id, AnswerRequest(decision=AnswerDecision.ACCEPT))
        check_answers(session, 1, application_id)

    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id, profile)

    assert _planned(engine, application_id) == {0: ("fill", SENTENCE), 1: ("fill", "50000")}


def test_any_other_number_field_is_filled_as_a_short_text_field(data_dir: Path, engine: Engine):
    _profile(data_dir)
    profile = load_profile(data_dir)
    profile = profile.model_copy(
        update={"identity": profile.identity.model_copy(update={"postal_code": "69003"})}
    )
    years = _field("Years of experience", "number")
    fields = [_field("Code postal", "number"), years, SALARY]
    application_id = _application(engine, fields, state="form_captured")
    drafted = AgentResult(
        output={"answers": {"1": [{"text": "6", "facts": ["F1"]}]}},
        usage=Usage(model="claude-opus-5-5"),
    )
    judged = AgentResult(
        output={"verdicts": [{"supported": True, "reason": None}]},
        usage=Usage(model="claude-haiku-5-5"),
    )
    backend = FakeBackend([drafted, judged])
    draft_application(AgentRunner(backend), engine, application_id, profile)
    with Session(engine) as session, session.begin():
        [answer] = session.scalars(select(DraftAnswer))  # the years only
        decide(session, 1, application_id, answer.id, AnswerRequest(decision=AnswerDecision.ACCEPT))
        check_answers(session, 1, application_id)

    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id, profile)

    [sent] = [json.loads(spec.input) for spec in backend.specs if spec.name == "drafting"]
    assert sent["questions"] == [{"field": 1, "label": years["label"], "type": "text"}]
    assert _planned(engine, application_id) == {
        0: ("fill", "69003"),
        1: ("fill", "6"),
        2: ("fill", "55000"),
    }
