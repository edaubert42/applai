"""The choice_picker (ADR 0019): a copilot form the extension read has its choice fields picked
as it is planned, without the browser, so the form_filler gets only what code could not hold. In
the real app on a real database; the models are mocked."""

import json
from pathlib import Path
from typing import Any

import pytest
from chrome_filling import filled_result, opens_its_tab
from chrome_reading import Chrome, form_read, get_application
from code_filling import (
    ALL_HELD,
    FILLED,
    FORM,
    PLANNED,
    WHY_TEXT,
    agent_names,
    code_fill_client,
    drafted_answers,
    filler_inputs,
    planned_application,
    post_form,
    read_field,
    read_locks,
    report_fills,
    start_code_fill,
    state_moves,
)
from code_filling import engine as engine  # fixture
from reviewed_choices import REVIEWED
from sqlalchemy import Engine

from applai.agents import AgentResult, Usage
from applai.offers.triage import prompt_facts
from applai.profile import load_profile
from applai.trace import trace

CONSENT = read_field("Consentement", "checkbox") | {
    "options": ["J'accepte que Northwind garde ma candidature deux ans"]
}
WORK = read_field("Êtes-vous autorisée à travailler en France ?", "radio") | {
    "options": ["Oui", "Non"]
}
GENDER = read_field("Genre", "select") | {"options": ["Femme", "Homme", "Non précisé"]}
KEPT_CVS = read_field("Sélectionnez votre CV", "radio") | {"options": ["CV_Camille_Martin.pdf"]}
COUNTRY = read_field("Pays", "select") | {"options": ["Belgique", "Samoa", "France", "Samoa"]}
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
    backend = Chrome(*drafted_answers(), _picked(picks))  # Review finds no result: it fails

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, CHOOSING)
        planned = get_application(engine, aid)
        report = report_fills(client, aid, CHOICES_HELD)

    [spec] = [spec for spec in backend.specs if spec.name == "choice_picker"]
    sent, profile = json.loads(spec.input), load_profile(tmp_path)
    assert (spec.model, spec.effort) == ("claude-sonnet-5-6", "medium")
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
    kept = [
        (7, CONSENT["label"], CONSENT["options"], "base_answers", base),
        (8, WORK["label"], ["Oui"], "base_answers", base),
        (9, "Genre", ["Femme"], fact.id, fact.text),
    ]
    keys = ("field", "label", "options", "rests_on", "text")
    assert planned.fill_choices == [dict(zip(keys, row, strict=True)) for row in kept]
    assert backend.settings == []  # no run in Chrome: neither the picker's nor a form_filler's
    assert report.status_code == 204
    assert state_moves(engine, aid).count(FILLED) == 1
    assert [f["value"] for f in get_application(engine, aid).filled_fields or []][7:] == [
        CONSENT["options"],
        "Oui",
        "Femme",
    ]
    assert agent_names(backend) == ["drafting", "drafting_judge", "choice_picker", "review"]


def test_the_list_of_the_cvs_a_site_keeps_is_no_pick_the_upload_selects_the_new_one(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, [*PLANNED, KEPT_CVS])
        plan = get_application(engine, aid).fill_plan or []

    assert "choice_picker" not in agent_names(backend)
    assert [a["kind"] for a in plan if a["value"] == "cv" or a["field"] == 7] == ["attach"]


@pytest.mark.parametrize(
    ("field", "option"),
    [(WORK, "Peut-être"), (COUNTRY, "Samoa")],  # not in the list; in it twice: which row?
    ids=["not-an-option", "an-option-written-twice"],
)
def test_a_pick_outside_its_options_fails_the_plan_moves_nothing_and_a_retry_plans_once(
    tmp_path: Path, engine: Engine, field: dict[str, Any], option: str
):
    wrong = {7: BLANK, 8: {"options": [option], "rests_on": "base_answers"}, 9: BLANK}
    backend = Chrome(*drafted_answers(), _picked(wrong))

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        post_form(client, aid, [*PLANNED, CONSENT, field, GENDER])
        failed = get_application(engine, aid)
        retried = client.post(f"/api/applications/{aid}/fill")

    assert (failed.state, failed.fill_plan, failed.fill_choices) == ("answers_checked", None, None)
    assert failed.fill_error == "agent choice_picker failed: schema_mismatch"
    runs = trace(engine, failed.offer_id).runs
    assert [(run.agent, run.outcome) for run in runs if run.agent == "choice_picker"] == [
        ("choice_picker", "schema_mismatch")
    ]
    application = get_application(engine, aid)
    assert (retried.status_code, application.state, application.fill_error) == (
        202,
        "answers_checked",
        None,
    )
    plan = application.fill_plan or []
    assert [a["field"] for a in plan if a["kind"] == "choose"] == []  # the form_filler's to pick
    assert application.fill_choices is None
    assert state_moves(engine, aid).count(FILLED) == 0
    assert agent_names(backend).count("choice_picker") == 1  # the retry is no code first fill


def test_a_form_whose_country_list_holds_one_country_twice_is_filled(
    tmp_path: Path, engine: Engine
):
    twice = {**GENDER, "options": ["Autre", "Autre"]}  # no option of its own: left blank
    fields = [*PLANNED, COUNTRY, twice]
    picks = {7: {"options": ["France"], "rests_on": "city"}, 8: BLANK}
    backend = Chrome(*drafted_answers(), _picked(picks), REVIEWED)

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, fields)
        report = report_fills(client, aid, ALL_HELD | {7: "held"})

    plan = get_application(engine, aid).fill_plan or []
    assert [(a["field"], a["value"]) for a in plan if a["kind"] == "choose"] == [(7, ["France"])]
    assert (report.status_code, state_moves(engine, aid).count(FILLED)) == (204, 1)


def test_a_required_choice_the_picker_leaves_blank_is_asked_in_review_and_not_the_form_fillers(
    tmp_path: Path, engine: Engine
):
    picks = {7: BLANK, 8: {"options": ["Oui"], "rests_on": "base_answers"}, 9: BLANK}
    fields = [*PLANNED, {**CONSENT, "required": False}, WORK, GENDER]
    backend = Chrome(*drafted_answers(), _picked(picks), REVIEWED)

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, fields)
        report = report_fills(client, aid, ALL_HELD | {8: "held"})
        read_locks(client)
        review = client.get(f"/api/applications/{aid}/review").json()

    assert (report.status_code, get_application(engine, aid).state) == (204, "filled")
    # Asked: the required field left blank, with its own options; not the optional one.
    assert [(c["field"], c["asked"]) for c in review["choices"]] == [
        (7, None),
        (8, None),
        (9, GENDER["options"]),
    ]
    assert filler_inputs(backend) == []


def test_a_pick_that_did_not_hold_is_all_the_form_filler_gets_and_every_pick_is_kept(
    tmp_path: Path, engine: Engine
):
    picks = {7: BLANK, 8: {"options": ["Oui"], "rests_on": "base_answers"}, 9: BLANK}
    backend = Chrome(
        *drafted_answers(), _picked(picks), filled_result(), during=opens_its_tab(engine)
    )

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, CHOOSING)
        report_fills(client, aid, ALL_HELD | {8: "option_missing"})
        read_locks(client)

    [sent] = filler_inputs(backend)
    choose = {"field": 8, "label": WORK["label"], "kind": "choose", "value": ["Oui"]}
    assert sent["actions"] == [choose]
    assert "choices" not in sent  # the fields left blank are not picked again
    application = get_application(engine, aid)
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
    results = [AgentResult(output=out, usage=Usage(model="claude")) for out in (drafted, judged)]
    backend = Chrome(form_read(*read), *results)

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client, code_fill=None)
        application = get_application(engine, aid)

    assert (application.state, application.fill_error) == ("answers_checked", None)
    assert "choice_picker" not in agent_names(backend)
    assert application.fill_choices is None
    assert [a["kind"] for a in application.fill_plan or []] == ["fill"] * 4 + ["attach", "fill"]
