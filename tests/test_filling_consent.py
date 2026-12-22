"""A required privacy-policy box, a lone checkbox, is ticked by the fill plan and shown ticked in
final validation; any other lone box is left to the candidate (#1015). In the real app, the
models mocked, the hook real."""

import json
from pathlib import Path
from typing import Any

import pytest
from chrome_filling import (
    FILLED,
    NOW,
    ask_for_fills,
    fill_client,
    filled_result,
    opens_its_tab,
    plan_fill,
)
from chrome_reading import CV, NAME, Chrome, add_application, get_application
from chrome_reading import engine as engine  # fixture
from reviewed_choices import REVIEWED, authorize
from sqlalchemy import Engine

from applai.agents import AgentResult

pytestmark = pytest.mark.usefixtures("profile_with_cv")

PRIVACY = "I have read the Privacy Policy"
CONSENT: dict[str, Any] = {"label": PRIVACY, "type": "checkbox", "required": True, "options": []}
ADULT = {**CONSENT, "label": "I am over 18"}
TICK = {"field": 2, "label": PRIVACY, "kind": "choose", "value": [PRIVACY]}


def _page(value: list[str] | None, unfilled: str | None = None) -> AgentResult:
    """The form_filler's run: the page shows the box ticked (its label), or not."""
    shown = [*FILLED, {"field": 2, "value": value, "file": None, "unfilled": unfilled}]
    output = {"fields": shown, "error": None, "unread_fields": []}
    return filled_result().model_copy(update={"output": output})


def _asking(engine: Engine, box: dict[str, Any]) -> int:
    """An application planned for the fictional Brightlake's form, the box its third field."""
    return add_application(
        engine, state="answers_checked", form_fields=[NAME, CV, box], read_in_chrome_at=NOW
    )


def _boxes(backend: Chrome, run: int) -> list[dict[str, Any]]:
    """The actions on the box the form_filler's run was sent."""
    return [a for a in json.loads(backend.specs[run].input)["actions"] if a["field"] == 2]


def _planned(engine: Engine, application_id: int) -> list[dict[str, Any]]:
    """The actions on the box of the plan stored, which a failed plan would not have."""
    plan = get_application(engine, application_id).fill_plan
    assert plan is not None
    return [a for a in plan if a["field"] == 2]


def test_a_required_privacy_box_is_planned_ticked_and_final_validation_shows_it_ticked(
    tmp_path: Path, engine: Engine
):
    application_id = _asking(engine, CONSENT)
    backend = Chrome(_page([PRIVACY]), REVIEWED, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        authorized = authorize(client, application_id).status_code

    assert _boxes(backend, 0) == [TICK]
    assert review["fields"][2]["value"] == [PRIVACY]
    assert (review["problems"], authorized) == ([], 204)


@pytest.mark.parametrize(
    "label",
    [
        "J'accepte que mes données soient traitées par Acme Sport dans le cadre de ma candidature.",
        "I agree that my data is processed by Acme Sport for this application.",
    ],
)
def test_a_required_box_consenting_to_my_data_being_processed_is_planned_and_reviewed_ticked(
    tmp_path: Path, engine: Engine, label: str
):
    """#1071: a box without « personnelles », seen on a Welcome to the Jungle form."""
    application_id = _asking(engine, {**CONSENT, "label": label})
    backend = Chrome(_page([label]), REVIEWED, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        authorized = authorize(client, application_id).status_code

    assert _boxes(backend, 0) == [{**TICK, "label": label, "value": [label]}]
    assert review["fields"][2]["value"] == [label]
    assert (review["problems"], authorized) == ([], 204)


@pytest.mark.parametrize(
    "label",
    [
        "J'accepte la politique de confidentialité",
        "Consentement au traitement des données personnelles",
        "I agree to the processing of my personal data",
        "J'accepte le RGPD *",
        "GDPR consent",
        # the CV kept for a stated time (#1298)
        "I agree to have my CV retained for two years. "
        "(J'accepte que mon CV soit conservé pendant deux ans)",
        "J'accepte que ma candidature soit conservée 24 mois",
        "I consent to my application being retained for two years",
        "I agree for my CV to be kept on file",
        "I consent to Acme Sport storing my CV",
        "I allow Acme Sport to keep my résumé on file for one year",
        "I hereby consent to my CV being kept",
        "I also agree that Acme Sport may keep my CV",
        "J\N{RIGHT SINGLE QUOTATION MARK}accepte que mon CV soit conservé",
        "J'accepte qu'Acme Sport conserve ma candidature",
        # a limit on how long is no refusal
        "J'accepte que mon CV soit conservé pour une durée n'excédant pas deux ans",
        "I agree to have my CV kept for no longer than two years",
        "I agree that my CV is stored, and not shared with anyone",
    ],
)
def test_each_wording_of_a_required_privacy_box_is_planned_ticked(
    tmp_path: Path, engine: Engine, label: str
):
    application_id = _asking(engine, {**CONSENT, "label": label})

    with fill_client(tmp_path, Chrome()) as client:
        planned = plan_fill(client, application_id)

    assert planned == 202
    assert _planned(engine, application_id) == [
        {"field": 2, "label": label, "kind": "choose", "value": [label]}
    ]


@pytest.mark.parametrize(
    "box",
    [
        {**CONSENT, "required": False},  # optional: a talent pool's, a newsletter's
        {**ADULT, "required": False},
        {**CONSENT, "label": "Keep my CV for two years", "required": False},
        {**CONSENT, "label": "Join our talent pool"},
    ],
)
def test_an_optional_box_or_one_not_about_privacy_is_never_ticked(
    tmp_path: Path, engine: Engine, box: dict[str, Any]
):
    application_id = _asking(engine, box)

    with fill_client(tmp_path, Chrome()) as client:
        planned = plan_fill(client, application_id)

    assert planned == 202
    assert _planned(engine, application_id) == []


@pytest.mark.parametrize(
    "label",
    [
        ADULT["label"],
        "J'ai plus de 18 ans",
        "Keep me informed when my application moves",
        "Do not store my application",
        "I don't want my CV to be kept",
        "I don\N{RIGHT SINGLE QUOTATION MARK}t want my CV to be kept",
        "I object to my CV being kept",
        "I wouldn\N{RIGHT SINGLE QUOTATION MARK}t like my CV to be kept",
        "Under no circumstances keep my CV",
        "Je n\N{RIGHT SINGLE QUOTATION MARK}autorise aucunement Acme Sport à conserver mon CV",
        "I do not agree to my CV being kept",
        "I agree not to have my CV kept",
        "I agree that Acme Sport won\N{RIGHT SINGLE QUOTATION MARK}t keep my CV",
        "I agree that Acme Sport doesn't keep my CV",
        "Acme Sport may keep my résumé on file",  # it asks for no agreement
        "Je m'oppose à ce que ma candidature soit conservée",
        "Je m\N{RIGHT SINGLE QUOTATION MARK}oppose à ce que mon CV soit conservé",
        "Je ne souhaite pas que mon CV soit conservé",
        "Je refuse que ma candidature soit conservée",
        "I have experience with data stored in a warehouse",
    ],
)
def test_a_required_box_not_about_privacy_is_not_ticked_and_stays_blocking(
    tmp_path: Path, engine: Engine, label: str
):
    application_id = _asking(engine, {**ADULT, "label": label})
    backend = Chrome(_page(None), REVIEWED, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        refused = authorize(client, application_id)

    assert _boxes(backend, 0) == []
    assert review["problems"] == [
        {"severity": "blocking", "field": label, "message": "required_empty"}
    ]
    assert (refused.status_code, refused.json()["detail"]) == (409, "validation_required_empty")
    assert get_application(engine, application_id).state == "reviewed"


def test_a_box_the_page_would_not_tick_blocks_and_fill_again_ticks_it_once(
    tmp_path: Path, engine: Engine
):
    application_id = _asking(engine, CONSENT)
    backend = Chrome(
        _page(None, "not_found"), REVIEWED, _page([PRIVACY]), REVIEWED, during=opens_its_tab(engine)
    )

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        refused = authorize(client, application_id)
        stayed = get_application(engine, application_id).state
        again = client.post(f"/api/applications/{application_id}/fill-again").status_code
        ask_for_fills(client)
        reviewed = client.get(f"/api/applications/{application_id}/review").json()
        authorized = authorize(client, application_id).status_code

    assert review["fields"][2]["unfilled"] == "not_found"
    assert review["problems"] == [
        {"severity": "blocking", "field": PRIVACY, "message": "required_empty"}
    ]
    assert (refused.status_code, refused.json()["detail"], stayed) == (
        409,
        "validation_required_empty",
        "reviewed",
    )
    assert [spec.name for spec in backend.specs] == ["form_filler", "review"] * 2
    assert (again, _boxes(backend, 0), _boxes(backend, 2)) == (204, [TICK], [TICK])
    assert (reviewed["problems"], authorized) == ([], 204)
