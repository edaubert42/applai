"""« Avez-vous déjà travaillé chez <company> ? » is answered from the candidate's employers: code
says whether the offer's company is one of them, the form_filler's pick cites them (ADR 0008).
In the real app; the models are mocked, the hook is real."""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session
from test_form_filler import (  # type: ignore[import-not-found]
    CV,
    FILLED,
    NAME,
    Chrome,
    _application,  # pyright: ignore[reportPrivateUsage]
    _client,  # pyright: ignore[reportPrivateUsage]
    _filled,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _plan,  # pyright: ignore[reportPrivateUsage]
    opens_its_tab,
)
from test_form_filler import engine as engine  # type: ignore[import-not-found]  # fixture
from test_form_filler import profile as profile  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentResult, Usage
from applai.models import Application, Offer
from applai.trace import trace

EMPLOYERS = ["Exemple Conseil", "Exemplé Banque SAS"]
FR = {"label": "Avez-vous déjà travaillé chez nous ?", "type": "radio", "required": True,
      "options": ["Oui", "Non"]}  # fmt: skip
EN = {**FR, "label": "Have you worked at this company before?", "options": ["Yes", "No"]}
REVIEWED = AgentResult(output={"problems": []},
                       usage=Usage(model="claude-sonnet-5-5", duration_ms=1))  # fmt: skip
BLANK = {"options": None, "rests_on": None}


def _employers(data_dir: Path, employers: list[str]) -> None:
    """The candidate lists their past employers in the profile."""
    path = data_dir / "profile.yaml"
    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    written["employers"] = employers
    path.write_text(yaml.safe_dump(written, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _asking(engine: Engine, company: str, field: dict[str, Any]) -> int:
    """A planned application of company's offer whose form asks field, choice field 2."""
    application_id = _application(engine, state="answers_checked", form_fields=[NAME, CV, field],
                                  read_in_chrome_at=None)  # fmt: skip
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, application_id).offer_id
        session.execute(update(Offer).where(Offer.id == offer_id).values(company=company))
    return application_id


def _page(shown: str | None, pick: dict[str, Any]) -> AgentResult:
    """The form_filler's run: the page shows shown on field 2, picked as pick."""
    field = {"field": 2, "value": shown, "file": None, "unfilled": None}
    return _filled().model_copy(update={"output": {"fields": [*FILLED, field], "error": None,
                                                   "unread_fields": [],
                                                   "choices": {"2": pick}}})  # fmt: skip


def _filled_and_reviewed(tmp_path: Path, engine: Engine, application_id: int,
                         *results: AgentResult) -> tuple[Chrome, dict[str, Any]]:  # fmt: skip
    """Plan and fill the application with results, then read its review."""
    backend = Chrome(*results, during=opens_its_tab(engine))
    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
    return backend, review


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
    _employers(tmp_path, ["Exemple Conseil", "Exemple Banque Privée"])
    application_id = _asking(engine, company, field)
    pick = {"options": [answer], "rests_on": "employers"}

    backend, review = _filled_and_reviewed(tmp_path, engine, application_id,
                                           _page(answer, pick), REVIEWED)  # fmt: skip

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
    _employers(tmp_path, EMPLOYERS)
    application_id = _asking(engine, company, FR)
    pick = {"options": ["Oui"], "rests_on": "employers"}

    backend, review = _filled_and_reviewed(tmp_path, engine, application_id,
                                           _page("Oui", pick), REVIEWED)  # fmt: skip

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
        _employers(tmp_path, employers)
    application_id = _asking(engine, company, FR)
    cited = {"options": ["Non"], "rests_on": "employers"}  # on a list the profile does not have

    backend = Chrome(_page("Non", cited), _page("Oui", BLANK), REVIEWED,
                     during=opens_its_tab(engine))  # fmt: skip
    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        failed = _get(engine, application_id)
        retried = _plan(client, application_id)  # « Réessayer », then the extension's ask
        _fills(client)
        _fills(client)  # filled: nothing runs again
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
