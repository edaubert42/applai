"""A required choice the form_filler left blank is asked in Review: the candidate's answer fills
it on « Remplir à nouveau » and is kept as a base answer the next forms cite; in the real app,
the models mocked, the hook real."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session
from test_form_filler import (  # type: ignore[import-not-found]
    _NOW,  # pyright: ignore[reportPrivateUsage]
    BLANK,
    CONTRACT,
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
from test_form_reader import CV  # type: ignore[import-not-found]
from test_validation_choices import REVIEWED  # type: ignore[import-not-found]

from applai.agents import AgentResult
from applai.models import Application, ChoiceAnswer, Offer
from applai.profile import load_profile

CONSENT: dict[str, Any] = {"label": "Un outil d'IA assiste le recruteur", "type": "radio",
                           "required": True, "options": ["J'accepte", "Je refuse"]}  # fmt: skip
NEWS: dict[str, Any] = {"label": "Newsletter d'Exemple Défense", "type": "checkbox",
                        "required": False, "options": ["Oui"]}  # fmt: skip
ASKING = [NAME, CV, CONTRACT, CONSENT, NEWS]  # choice fields 2, 3 (required) and 4 (optional)
PICKS = {"2": {"options": ["CDI"], "rests_on": "offer.contract_type"}, "3": BLANK, "4": BLANK}
REFUSE = ["Je refuse"]


def _page(
    picks: dict[str, Any], consent: str | None = None, choices: int = 3
) -> AgentResult:
    """The form_filler's run: what the page shows once filled, and its picks."""
    values = [(2, "CDI"), (3, consent), (4, None)] if choices == 3 else [(2, consent)]
    shown = [*FILLED, *({"field": i, "value": v, "file": None, "unfilled": None}
                        for i, v in values)]  # fmt: skip
    output = {"fields": shown, "error": None, "unread_fields": [], "choices": picks}
    return _filled().model_copy(update={"output": output})


def _asking(engine: Engine, fields: list[dict[str, Any]] = ASKING) -> int:
    """An application of a CDI offer added by URL, planned for the fictional Exemple Défense's
    form."""
    application_id = _application(engine, state="answers_checked", form_fields=fields,
                                  read_in_chrome_at=_NOW)  # fmt: skip
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, application_id).offer_id
        session.execute(update(Offer).where(Offer.id == offer_id).values(contract="CDI"))
    return application_id


def _answer(client: TestClient, application_id: int, field: int, options: list[str]) -> Any:
    return client.post(f"/api/applications/{application_id}/choices/{field}",
                       json={"options": options})  # fmt: skip


def _review(client: TestClient, application_id: int) -> dict[str, Any]:
    return client.get(f"/api/applications/{application_id}/review").json()


def _authorize(client: TestClient, application_id: int) -> Any:
    return client.post(f"/api/applications/{application_id}/validate-and-authorize",
                       json={"state": "reviewed"})  # fmt: skip


def _answers(engine: Engine) -> list[tuple[str, list[str]]]:
    with Session(engine) as session:
        return [(a.label, a.options) for a in session.scalars(select(ChoiceAnswer))]


def test_a_required_choice_left_blank_is_asked_in_review_with_its_options_and_blocks(
    tmp_path: Path, engine: Engine
):
    application_id = _asking(engine)
    backend = Chrome(_page(PICKS), REVIEWED, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        review = _review(client, application_id)
        refused = _authorize(client, application_id)

    # Asked: the required one left blank, with its own options; not the optional one, nor a pick.
    assert [(c["field"], c["asked"]) for c in review["choices"]] == [
        (2, None), (3, CONSENT["options"]), (4, None)]  # fmt: skip
    assert review["problems"] == [
        {"severity": "blocking", "field": CONSENT["label"], "message": "required_empty"}]
    assert (refused.status_code, refused.json()["detail"]) == (409, "validation_required_empty")


def test_the_answer_fills_its_field_on_fill_again_and_unblocks_the_form(
    tmp_path: Path, engine: Engine
):
    application_id = _asking(engine)
    backend = Chrome(_page(PICKS), REVIEWED, _page({"2": PICKS["2"], "4": BLANK}, REFUSE[0]),
                     REVIEWED, during=opens_its_tab(engine))  # fmt: skip

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        answered = _answer(client, application_id, 3, REFUSE).status_code
        still = _authorize(client, application_id).json()["detail"]  # the page is not filled yet
        again = client.post(f"/api/applications/{application_id}/fill-again").status_code
        _fills(client)
        review = _review(client, application_id)
        authorized = _authorize(client, application_id).status_code

    sent = json.loads(backend.specs[2].input)  # the second form_filler run's
    assert (answered, still, again) == (204, "validation_required_empty", 204)
    assert sent["choices"] == [2, 4]  # the answered field is no longer the agent's to pick
    assert {"field": 3, "label": CONSENT["label"], "kind": "choose",
            "value": REFUSE} in sent["actions"]  # fmt: skip
    assert review["choices"][1] == {"field": 3, "label": CONSENT["label"], "options": REFUSE,
                                    "rests_on": "candidate", "text": None,
                                    "asked": CONSENT["options"]}  # fmt: skip
    assert (review["problems"], authorized) == ([], 204)


def test_the_answer_is_a_base_answer_the_next_form_with_the_same_question_cites(
    tmp_path: Path, engine: Engine
):
    first = _asking(engine)
    # The next form asks the same question, written otherwise: its folded label is the same.
    same = {**CONSENT, "label": " UN OUTIL D'IA ASSISTE LE RECRUTEUR ", "type": "select"}
    other = _asking(engine, [NAME, CV, same])
    cited = {"2": {"options": REFUSE, "rests_on": "base_answers"}}
    backend = Chrome(_page(PICKS), REVIEWED, _page(cited, REFUSE[0], choices=1),
                     during=opens_its_tab(engine))  # fmt: skip

    with _client(tmp_path, backend) as client:
        _plan(client, first)
        _fills(client)
        _answer(client, first, 3, ["J'accepte"])
        _answer(client, first, 3, REFUSE)  # answered again: the answer kept is replaced
        _plan(client, other)
        _fills(client)

    sent = json.loads(backend.specs[2].input)
    profile_answers = load_profile(tmp_path).base_answers.keys()
    assert _answers(engine) == [(CONSENT["label"], REFUSE)]
    assert sent["base_answers"].keys() == {*profile_answers, CONSENT["label"]}
    assert sent["base_answers"][CONSENT["label"]] == REFUSE
    [choice] = _get(engine, other).fill_choices or []
    assert (choice["options"], choice["rests_on"]) == (REFUSE, "base_answers")
    assert json.loads(choice["text"])[CONSENT["label"]] == REFUSE  # cited as sent


@pytest.mark.parametrize("options", [
    ["Peut-être"],  # not one of its options
    ["J'accepte", "Je refuse"],  # two on a radio
    [],  # none
])  # fmt: skip
def test_an_answer_off_the_fields_options_is_refused_and_stores_nothing(
    tmp_path: Path, engine: Engine, options: list[str]
):
    application_id = _asking(engine)
    backend = Chrome(_page(PICKS), REVIEWED, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        refused = _answer(client, application_id, 3, options).status_code
        not_asked = _answer(client, application_id, 2, ["CDD"]).status_code  # the agent's pick
        review = _review(client, application_id)
        blocked = _authorize(client, application_id).json()["detail"]
        stored = _answers(engine)
        retried = _answer(client, application_id, 3, REFUSE).status_code

    assert (refused, not_asked, stored) == (422, 409, [])
    assert review["choices"][1]["options"] is None
    assert [c["options"] for c in _get(engine, application_id).fill_choices or []] == [
        ["CDI"], REFUSE, None]  # fmt: skip
    assert (blocked, retried, _answers(engine)) == (
        "validation_required_empty", 204, [(CONSENT["label"], REFUSE)])  # fmt: skip


def test_an_answer_given_while_the_form_is_filled_again_is_kept(tmp_path: Path, engine: Engine):
    application_id = _asking(engine)
    answered: list[int] = []
    opening = opens_its_tab(engine)

    def during(settings: Path) -> None:  # the candidate answers while the agent fills
        opening(settings)
        if len(backend.hooks) == 2:
            with _client(tmp_path, Chrome()) as other:
                answered.append(_answer(other, application_id, 3, REFUSE).status_code)

    backend = Chrome(_page(PICKS), REVIEWED, _page(PICKS), REVIEWED, during=during)

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        client.post(f"/api/applications/{application_id}/fill-again")
        _fills(client)

    assert answered == [204]
    assert [c["options"] for c in _get(engine, application_id).fill_choices or []] == [
        ["CDI"], REFUSE, None]  # the run's blank pick does not erase the answer  # fmt: skip
    assert _answers(engine) == [(CONSENT["label"], REFUSE)]
