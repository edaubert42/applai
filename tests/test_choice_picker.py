"""The choice_picker (ADR 0019): a copilot form the extension read has its choice fields picked
as it is planned, without the browser, so the form_filler gets only what code could not hold. In
the real app on a real database; the models are mocked."""

import json
from pathlib import Path
from typing import Any

from sqlalchemy import Engine
from test_code_fill import (  # type: ignore[import-not-found]
    ALL_HELD,
    FILLED,
    FORM,
    PLANNED,
    WHY_TEXT,
    Chrome,
    _agents,  # pyright: ignore[reportPrivateUsage]
    _client,  # pyright: ignore[reportPrivateUsage]
    _drafted,  # pyright: ignore[reportPrivateUsage]
    _field,  # pyright: ignore[reportPrivateUsage]
    _filler_inputs,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _locks,  # pyright: ignore[reportPrivateUsage]
    _moves,  # pyright: ignore[reportPrivateUsage]
    _planned,  # pyright: ignore[reportPrivateUsage]
    _post,  # pyright: ignore[reportPrivateUsage]
    _report,  # pyright: ignore[reportPrivateUsage]
    _start,  # pyright: ignore[reportPrivateUsage]
)
from test_code_fill import engine as engine  # type: ignore[import-not-found]  # fixture
from test_form_filler import _filled, opens_its_tab  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_form_reader import _read  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_validation_choices import REVIEWED  # type: ignore[import-not-found]

from applai.agents import AgentResult, Usage
from applai.offers.triage import prompt_facts
from applai.profile import load_profile
from applai.trace import trace

CONSENT = _field("Consentement", "checkbox") | {
    "options": ["J'accepte que Northwind garde ma candidature deux ans"]
}
WORK = _field("Êtes-vous autorisée à travailler en France ?", "radio") | {"options": ["Oui", "Non"]}
GENDER = _field("Genre", "select") | {"options": ["Femme", "Homme", "Non précisé"]}
CHOOSING = [*PLANNED, CONSENT, WORK, GENDER]  # choice fields 7, 8 and 9
BLANK = {"options": None, "rests_on": None}  # nothing the candidate gave settles it
CHOICES_HELD = ALL_HELD | {7: "held", 8: "held", 9: "held"}


def _picked(picks: dict[int, dict[str, Any]]) -> AgentResult:
    output = {"choices": {str(field): pick for field, pick in picks.items()}}
    return AgentResult(output=output, usage=Usage(model="claude-sonnet-5-5", duration_ms=4000))


def _as_read(field: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in field.items() if value is not None}


def test_each_pick_is_a_choose_action_of_the_plan_and_kept_with_what_it_rests_on_without_chrome(
    tmp_path: Path, engine: Engine
):
    fact = prompt_facts(load_profile(tmp_path))[0]
    picks = {
        7: {"options": CONSENT["options"], "rests_on": "base_answers"},
        8: {"options": ["Oui"], "rests_on": "base_answers"},
        9: {"options": ["Femme"], "rests_on": fact.id},
    }
    backend = Chrome(*_drafted(), _picked(picks))  # Review finds no result: it fails

    with _client(tmp_path, backend) as client:
        aid = _planned(client, engine, CHOOSING)
        planned = _get(engine, aid)
        report = _report(client, aid, CHOICES_HELD)

    [spec] = [spec for spec in backend.specs if spec.name == "choice_picker"]
    sent, profile = json.loads(spec.input), load_profile(tmp_path)
    assert (spec.model, spec.effort) == ("claude-sonnet-5-5", "medium")
    assert sent["choices"] == [7, 8, 9]
    assert sent["fields"] == [{"field": i, **_as_read(CHOOSING[i])} for i in (7, 8, 9)]
    assert sent["facts"] == [{"id": f.id, "text": f.text} for f in prompt_facts(profile)]
    assert (sent["city"], sent["targets"]["contracts"]) == (
        profile.identity.city,
        ["permanent", "freelance"],
    )
    assert sent["base_answers"].keys() == profile.base_answers.keys()
    assert "which contract the candidate seeks" in spec.system_prompt
    chosen = [(a["field"], a["value"]) for a in planned.fill_plan or [] if a["kind"] == "choose"]
    assert chosen == [(7, CONSENT["options"]), (8, ["Oui"]), (9, ["Femme"])]
    base = json.dumps(sent["base_answers"], ensure_ascii=False)
    assert planned.fill_choices == [
        {"field": 7, "label": CONSENT["label"], "options": CONSENT["options"],
         "rests_on": "base_answers", "text": base},
        {"field": 8, "label": WORK["label"], "options": ["Oui"], "rests_on": "base_answers",
         "text": base},
        {"field": 9, "label": "Genre", "options": ["Femme"], "rests_on": fact.id,
         "text": fact.text},
    ]  # fmt: skip
    assert backend.settings == []  # no run in Chrome: neither the picker's nor a form_filler's
    assert report.status_code == 204
    assert _moves(engine, aid).count(FILLED) == 1
    assert [f["value"] for f in _get(engine, aid).filled_fields or []][7:] == [
        CONSENT["options"],
        "Oui",
        "Femme",
    ]
    assert _agents(backend) == ["drafting", "drafting_judge", "choice_picker", "review"]


def test_a_pick_outside_its_options_fails_the_plan_moves_nothing_and_a_retry_plans_once(
    tmp_path: Path, engine: Engine
):
    wrong = {7: BLANK, 8: {"options": ["Peut-être"], "rests_on": "base_answers"}, 9: BLANK}
    backend = Chrome(*_drafted(), _picked(wrong))

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        _post(client, aid, CHOOSING)
        failed = _get(engine, aid)
        retried = client.post(f"/api/applications/{aid}/fill")

    assert (failed.state, failed.fill_plan, failed.fill_choices) == ("answers_checked", None, None)
    assert failed.fill_error == "agent choice_picker failed: schema_mismatch"
    runs = trace(engine, failed.offer_id).runs
    assert [(run.agent, run.outcome) for run in runs if run.agent == "choice_picker"] == [
        ("choice_picker", "schema_mismatch")
    ]
    application = _get(engine, aid)
    assert (retried.status_code, application.state, application.fill_error) == (
        202,
        "answers_checked",
        None,
    )
    plan = application.fill_plan or []
    assert [a["field"] for a in plan if a["kind"] == "choose"] == []  # the form_filler's to pick
    assert application.fill_choices is None
    assert _moves(engine, aid).count(FILLED) == 0
    assert _agents(backend).count("choice_picker") == 1  # the retry is no code first fill


def test_a_required_choice_the_picker_leaves_blank_is_asked_in_review_and_not_the_form_fillers(
    tmp_path: Path, engine: Engine
):
    picks = {7: BLANK, 8: {"options": ["Oui"], "rests_on": "base_answers"}, 9: BLANK}
    fields = [*PLANNED, {**CONSENT, "required": False}, WORK, GENDER]
    backend = Chrome(*_drafted(), _picked(picks), REVIEWED)

    with _client(tmp_path, backend) as client:
        aid = _planned(client, engine, fields)
        report = _report(client, aid, ALL_HELD | {8: "held"})
        _locks(client)
        review = client.get(f"/api/applications/{aid}/review").json()

    assert (report.status_code, _get(engine, aid).state) == (204, "filled")
    # Asked: the required field left blank, with its own options; not the optional one.
    assert [(c["field"], c["asked"]) for c in review["choices"]] == [
        (7, None),
        (8, None),
        (9, GENDER["options"]),
    ]
    assert _filler_inputs(backend) == []


def test_a_pick_that_did_not_hold_is_all_the_form_filler_gets_and_every_pick_is_kept(
    tmp_path: Path, engine: Engine
):
    picks = {7: BLANK, 8: {"options": ["Oui"], "rests_on": "base_answers"}, 9: BLANK}
    backend = Chrome(*_drafted(), _picked(picks), _filled(), during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        aid = _planned(client, engine, CHOOSING)
        _report(client, aid, ALL_HELD | {8: "option_missing"})
        _locks(client)

    [sent] = _filler_inputs(backend)
    assert sent["actions"] == [{"field": 8, "label": WORK["label"], "kind": "choose",
                                "value": ["Oui"]}]  # fmt: skip
    assert "choices" not in sent  # the fields left blank are not picked again
    application = _get(engine, aid)
    assert application.state == "filled"
    assert [(c["field"], c["options"]) for c in application.fill_choices or []] == [
        (7, None),
        (8, ["Oui"]),
        (9, None),
    ]


def test_a_form_the_form_reader_read_is_planned_as_today_with_no_choice_picker(
    tmp_path: Path, engine: Engine
):
    read = [_as_read(field) for field in [*FORM, GENDER]]
    drafted = {"answers": {"5": [{"text": WHY_TEXT, "facts": ["F3"]}]}}  # the one question
    judged = {"verdicts": [{"supported": True, "reason": None}]}
    backend = Chrome(_read(*read), *(AgentResult(output=output, usage=Usage(model="claude"))
                                     for output in (drafted, judged)))  # fmt: skip

    with _client(tmp_path, backend) as client:
        aid = _start(client, code_fill=None)
        application = _get(engine, aid)

    assert (application.state, application.fill_error) == ("answers_checked", None)
    assert "choice_picker" not in _agents(backend)
    assert application.fill_choices is None
    assert [a["kind"] for a in application.fill_plan or []] == ["fill"] * 4 + ["attach", "fill"]
