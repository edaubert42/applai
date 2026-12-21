"""« Avez-vous déjà travaillé chez <company> ? » is answered from the candidate's employers: code
says whether the offer's company is one of them, the form_filler's pick cites them (ADR 0008).
In the real app; the models are mocked, the hook is real."""

import json
from pathlib import Path
from typing import Any

import pytest
from choice_fields import BLANK
from chrome_filling import (
    ask_for_fills,
    fill_client,
    opens_its_tab,
    plan_fill,
)
from employer_answers import (
    EMPLOYERS,
    FR,
    REVIEWED,
    asking_application,
    filled_and_reviewed,
    filled_page,
    write_employers,
)
from sqlalchemy import Engine
from test_form_reader import (  # type: ignore[import-not-found]
    Chrome,
    _get,  # pyright: ignore[reportPrivateUsage]
)
from test_form_reader import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.trace import trace

pytestmark = pytest.mark.usefixtures("profile_with_cv")

EN = {**FR, "label": "Have you worked at this company before?", "options": ["Yes", "No"]}


def _sent(backend: Chrome) -> dict[str, Any]:
    """What the form_filler's first run was sent."""
    spec = next(spec for spec in backend.specs if spec.name == "form_filler")
    return json.loads(spec.input)


@pytest.mark.parametrize(
    ("field", "company", "answer"),
    [(FR, "Exemple Auto", "Non"), (EN, "Exemple Auto", "No"), (FR, "Exemple Banque", "Non")],
)  # Exemple Banque Privée only starts like Exemple Banque: another company
def test_a_company_not_among_the_employers_is_answered_no_citing_them(
    tmp_path: Path, engine: Engine, field: dict[str, Any], company: str, answer: str
):
    write_employers(tmp_path, ["Exemple Conseil", "Exemple Banque Privée"])
    application_id = asking_application(engine, company, field)
    pick = {"options": [answer], "rests_on": "employers"}

    backend, review = filled_and_reviewed(tmp_path, engine, application_id,
                                           filled_page(answer, pick), REVIEWED)  # fmt: skip

    sent = _sent(backend)
    employers = {"names": ["Exemple Conseil", "Exemple Banque Privée"], "company": company,
                 "worked_here": False}  # fmt: skip
    assert sent["employers"] == employers
    assert "worked at the offer's company before" in backend.specs[0].system_prompt
    assert review["state"] == "reviewed" and review["problems"] == []
    assert review["choices"] == [{"field": 2, "label": field["label"], "options": [answer],
                                  "rests_on": "employers",
                                  "text": json.dumps(employers, ensure_ascii=False),
                                  "asked": None}]  # fmt: skip


@pytest.mark.parametrize("company", ["Exemple Banque", "EXEMPLE BANQUE SA", "exemple-banque"])
def test_a_company_among_the_employers_folded_and_without_its_legal_form_is_answered_yes(
    tmp_path: Path, engine: Engine, company: str
):
    write_employers(tmp_path, EMPLOYERS)
    application_id = asking_application(engine, company, FR)
    pick = {"options": ["Oui"], "rests_on": "employers"}

    backend, review = filled_and_reviewed(tmp_path, engine, application_id,
                                           filled_page("Oui", pick), REVIEWED)  # fmt: skip

    assert _sent(backend)["employers"] == {"names": EMPLOYERS, "company": company,
                                           "worked_here": True}  # fmt: skip
    assert [(c["options"], c["rests_on"]) for c in review["choices"]] == [(["Oui"], "employers")]
    assert review["problems"] == []


@pytest.mark.parametrize(("employers", "company"), [
    ([], "Exemple Auto"),  # the profile lists none
    (EMPLOYERS, "")])  # an offer added by its URL, its company unread  # fmt: skip
def test_without_employers_the_choice_stays_blank_and_review_blocks(
    tmp_path: Path, engine: Engine, employers: list[str], company: str
):
    if employers:
        write_employers(tmp_path, employers)
    application_id = asking_application(engine, company, FR)
    cited = {"options": ["Non"], "rests_on": "employers"}  # on a list the profile does not have

    backend = Chrome(filled_page("Non", cited), filled_page("Oui", BLANK), REVIEWED,
                     during=opens_its_tab(engine))  # fmt: skip
    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        failed = _get(engine, application_id)
        retried = plan_fill(client, application_id)  # « Réessayer », then the extension's ask
        ask_for_fills(client)
        ask_for_fills(client)  # filled: nothing runs again
        review = client.get(f"/api/applications/{application_id}/review").json()

    assert "employers" not in _sent(backend)
    assert (failed.state, failed.fill_error, failed.fill_choices) == (
        "answers_checked", "fill_agent_unreadable", None)  # fmt: skip
    assert (retried, review["state"], len(backend.hooks)) == (202, "reviewed", 2)
    assert review["choices"] == [{"field": 2, "label": FR["label"], "options": None,
                                  "rests_on": None, "text": None,
                                  "asked": ["Oui", "Non"]}]  # the candidate answers it  # fmt: skip
    # The page shows « Oui », its default: still empty, as the form_filler picked nothing.
    assert review["problems"] == [
        {"severity": "blocking", "field": FR["label"], "message": "required_empty"}
    ]
    assert [run.outcome for run in trace(engine, failed.offer_id).runs[:2]] == [
        "schema_mismatch", "ok"]  # fmt: skip
