"""A select or radio the form_filler picks an option of is recorded as filled only when the page
shows that option, and a field left unfilled never leaves a review with no blocking problem."""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session
from test_form_filler import (  # type: ignore[import-not-found]
    _NOW,  # pyright: ignore[reportPrivateUsage]
    CHOOSING,
    CONTRACT,
    FILLED,
    HOW,
    PICKS,
    REMOTE,
    _chose,  # pyright: ignore[reportPrivateUsage]
    _client,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _plan,  # pyright: ignore[reportPrivateUsage]
    opens_its_tab,
)
from test_form_filler import profile as profile  # type: ignore[import-not-found]  # fixture
from test_form_reader import Chrome, _application, _get  # type: ignore[import-not-found]
from test_form_reader import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentResult, Usage
from applai.form.review_form import UNFILLED
from applai.models import Application, Offer

JOBTEASER = {"contract": "CDI", "source": "alert_jobteaser"}
USAGE = Usage(model="claude-sonnet-5-5", duration_ms=1, cost_usd=0.01)
NO_PROBLEM = AgentResult(output={"problems": []}, usage=USAGE)


def _shown(**values: Any) -> AgentResult:
    """The run's report, the page showing values (by field number) on the choice fields."""
    shown = {i: {"field": i, "value": None, "file": None, "unfilled": None} for i in (2, 3, 4)}
    for i, value in values.items():
        shown[int(i)] = {
            **shown[int(i)],
            **(value if isinstance(value, dict) else {"value": value}),
        }
    picked = _chose(PICKS)
    return picked.model_copy(update={"output": {
        **picked.output, "fields": [*FILLED, *shown.values()]}})  # fmt: skip


def _form(engine: Engine, fields: list[dict[str, Any]]) -> int:
    """A planned application of the offer, whose form is fields."""
    application_id = _application(engine, state="answers_checked", read_in_chrome_at=_NOW,
                                  form_fields=fields)  # fmt: skip
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, application_id).offer_id
        session.execute(update(Offer).where(Offer.id == offer_id).values(**JOBTEASER))
    return application_id


def _fill(tmp_path: Path, engine: Engine, report: AgentResult, fields: list[dict[str, Any]]):
    """The form of fields, filled with the agent's report and reviewed; the stored application
    and the review the candidate sees."""
    application_id = _form(engine, fields)
    backend = Chrome(report, NO_PROBLEM, during=opens_its_tab(engine))
    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
    return _get(engine, application_id), review


def _filled(application: Any) -> dict[int, dict[str, Any]]:
    fields: list[dict[str, Any]] = application.filled_fields or []
    return {f["field"]: f for f in fields}


def test_a_select_showing_the_planned_option_is_recorded_with_it(tmp_path: Path, engine: Engine):
    shown = {"2": "cdi", "3": "JobTeaser", "4": None}  # compared folded

    application, review = _fill(tmp_path, engine, _shown(**shown), CHOOSING)

    assert [_filled(application)[i]["value"] for i in (2, 3)] == ["cdi", "JobTeaser"]
    assert all(_filled(application)[i]["unfilled"] is None for i in (2, 3))
    assert review["problems"] == [
        {"severity": "blocking", "field": REMOTE["label"], "message": "required_empty"}
    ]


@pytest.mark.parametrize("shown", ["LinkedIn", None, ""])
def test_a_select_not_showing_the_planned_option_is_unfilled_and_keeps_its_choice(
    tmp_path: Path, engine: Engine, shown: str | None
):
    report = _shown(**{"2": "CDI", "3": shown})  # « LinkedIn » is an option the pick is not

    application, review = _fill(tmp_path, engine, report, CHOOSING)

    assert application.state == "reviewed"
    assert _filled(application)[3] | {"value": None} == {
        "field": 3,
        "value": None,
        "file": None,
        "unfilled": "option_missing",
    }
    assert _filled(application)[2]["value"] == "CDI"
    assert [c["options"] for c in application.fill_choices or []] == [["CDI"], ["JobTeaser"], None]
    assert {"severity": "blocking", "field": HOW["label"], "message": "required_empty"} in (
        review["problems"]
    )


def test_a_radio_not_showing_the_option_chosen_for_it_is_unfilled(tmp_path: Path, engine: Engine):
    fields = [*CHOOSING[:4], {**REMOTE, "required": False}]
    picks = {**PICKS, "4": {"options": ["Oui"], "rests_on": "base_answers"}}
    picked = _chose(picks)
    report = picked.model_copy(
        update={
            "output": {
                **picked.output,
                "fields": [*FILLED, *_shown(**{"4": "Non"}).output["fields"][2:]],
            }
        }
    )

    application, _ = _fill(tmp_path, engine, report, fields)

    assert _filled(application)[4]["value"] is None
    assert _filled(application)[4]["unfilled"] == "option_missing"
    assert (application.fill_choices or [])[2]["options"] == ["Oui"]


def test_a_country_code_select_showing_another_option_than_code_planned_is_unfilled(
    tmp_path: Path, engine: Engine
):
    dial = {
        **CONTRACT,
        "label": "Country Phone Code",
        "options": ["Belgique (+32)", "France (+33)"],
    }
    phone: dict[str, Any] = {**CONTRACT, "label": "Phone Number", "type": "text", "options": []}
    shown = [{"field": 0, "value": "Belgique (+32)", "file": None, "unfilled": None},
             {"field": 1, "value": "6 00 00 00 00", "file": None, "unfilled": None}]  # fmt: skip
    report = AgentResult(output={"fields": shown, "error": None, "unread_fields": []}, usage=USAGE)

    application, review = _fill(tmp_path, engine, report, [dial, phone])

    assert (application.fill_plan or [])[0]["value"] == ["France (+33)"]
    assert _filled(application)[0]["unfilled"] == "option_missing"
    assert _filled(application)[1]["unfilled"] is None
    assert [p["field"] for p in review["problems"]] == ["Country Phone Code"]


def test_an_optional_field_left_unfilled_is_a_blocking_problem_the_form_gate_refuses(
    tmp_path: Path, engine: Engine
):
    optional = {**HOW, "required": False}
    fields = [*CHOOSING[:3], optional, {**REMOTE, "required": False}]
    report = _shown(**{"2": "CDI", "3": {"value": "LinkedIn"}, "4": None})

    application_id = _form(engine, fields)
    backend = Chrome(report, NO_PROBLEM, during=opens_its_tab(engine))
    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        gate = _validate(client, application_id)

    assert _get(engine, application_id).state == "reviewed"
    assert review["problems"] == [
        {"severity": "blocking", "field": optional["label"], "message": UNFILLED}
    ]
    assert gate.status_code == 409
    assert gate.json()["detail"] == "validation_required_empty"
    assert _get(engine, application_id).send_authorized_at is None


def test_a_field_left_unfilled_is_flagged_once_even_when_required(tmp_path: Path, engine: Engine):
    report = _shown(**{"2": "CDI", "3": "JobTeaser", "4": {"unfilled": "not_found"}})

    _, review = _fill(tmp_path, engine, report, [*CHOOSING[:4], {**REMOTE, "required": True}])

    assert [p["message"] for p in review["problems"] if p["field"] == REMOTE["label"]] == [
        "required_empty"
    ]


def _validate(client: TestClient, application_id: int):
    """« Tout est bon, envoyer » on the screen of a reviewed form."""
    return client.post(
        f"/api/applications/{application_id}/validate-and-authorize", json={"state": "reviewed"}
    )
