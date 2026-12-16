"""A required choice the form_filler left blank is asked in Review: the candidate's answer fills
it on « Remplir à nouveau » and is kept as a base answer the next forms cite; in the real app,
the models mocked, the hook real."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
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
from test_validation_choices import (  # type: ignore[import-not-found]
    REVIEWED,
    _authorize,  # pyright: ignore[reportPrivateUsage]
)

from applai.agents import AgentResult
from applai.models import ChoiceAnswer
from applai.profile import load_profile

CONSENT: dict[str, Any] = {"label": "Un outil d'IA assiste le recruteur", "type": "radio",
                           "required": True, "options": ["J'accepte", "Je refuse"]}  # fmt: skip
ASKING = [NAME, CV, {**CONTRACT, "required": False}, CONSENT]  # choice fields 2 and 3
PICKS, REFUSE = {"2": BLANK, "3": BLANK}, ["Je refuse"]  # no fact settles either


def _page(picks: dict[str, Any], consent: str | None = None, at: int = 3) -> AgentResult:
    """The form_filler's run: what the page shows once filled, the consent at field at, and its
    picks."""
    shown = [*FILLED, *({"field": i, "value": consent if i == at else None, "file": None,
                         "unfilled": None} for i in range(2, at + 1))]  # fmt: skip
    output = {"fields": shown, "error": None, "unread_fields": [], "choices": picks}
    return _filled().model_copy(update={"output": output})


def _asking(engine: Engine, fields: list[dict[str, Any]] = ASKING) -> int:
    """An application planned for the fictional Exemple Défense's form, its offer added by URL."""
    return _application(engine, state="answers_checked", form_fields=fields,
                        read_in_chrome_at=_NOW)  # fmt: skip


def _answer(client: TestClient, application_id: int, field: int, options: list[str]) -> int:
    return client.post(f"/api/applications/{application_id}/choices/{field}",
                       json={"options": options}).status_code  # fmt: skip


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
        review = client.get(f"/api/applications/{application_id}/review").json()
        refused = _authorize(client, application_id)

    # Asked: the required field left blank, with its own options; not the optional one.
    assert [(c["field"], c["asked"]) for c in review["choices"]] == [
        (2, None), (3, CONSENT["options"])]  # fmt: skip
    assert [p["field"] for p in review["problems"]] == [CONSENT["label"]]
    assert (refused.status_code, refused.json()["detail"]) == (409, "validation_required_empty")


def test_the_answer_fills_its_field_on_fill_again_and_unblocks_the_form(
    tmp_path: Path, engine: Engine
):
    application_id = _asking(engine)
    backend = Chrome(_page(PICKS), REVIEWED, _page({"2": BLANK}, REFUSE[0]), REVIEWED,
                     during=opens_its_tab(engine))  # fmt: skip

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        answered = _answer(client, application_id, 3, REFUSE)
        still = _authorize(client, application_id).json()["detail"]  # the page is not filled yet
        again = client.post(f"/api/applications/{application_id}/fill-again").status_code
        _fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        authorized = _authorize(client, application_id).status_code

    sent = json.loads(backend.specs[2].input)  # the second form_filler run's
    assert (answered, still, again) == (204, "validation_required_empty", 204)
    assert sent["choices"] == [2]  # the answered field is no longer the agent's to pick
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
    other = _asking(engine, [NAME, CV, {**CONSENT, "label": " UN OUTIL D'IA ASSISTE LE RECRUTEUR"}])
    cited = {"2": {"options": REFUSE, "rests_on": "base_answers"}}
    backend = Chrome(_page(PICKS), REVIEWED, _page(cited, REFUSE[0], at=2),
                     during=opens_its_tab(engine))  # fmt: skip

    with _client(tmp_path, backend) as client:
        _plan(client, first)
        _fills(client)
        _answer(client, first, 3, ["J'accepte"])
        _answer(client, first, 3, REFUSE)  # answered again: the answer kept is replaced
        _plan(client, other)
        _fills(client)

    sent = json.loads(backend.specs[2].input)
    assert _answers(engine) == [(CONSENT["label"], REFUSE)]
    assert sent["base_answers"].keys() == {*load_profile(tmp_path).base_answers, CONSENT["label"]}
    assert sent["base_answers"][CONSENT["label"]] == REFUSE
    [choice] = _get(engine, other).fill_choices or []
    assert (choice["options"], choice["rests_on"]) == (REFUSE, "base_answers")
    assert json.loads(choice["text"])[CONSENT["label"]] == REFUSE  # cited as sent


@pytest.mark.parametrize("options", [["Peut-être"], ["J'accepte", "Je refuse"], []])
def test_an_answer_off_the_fields_options_is_refused_and_stores_nothing(
    tmp_path: Path, engine: Engine, options: list[str]
):
    application_id = _asking(engine)
    backend = Chrome(_page(PICKS), REVIEWED, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        refused = _answer(client, application_id, 3, options)  # not its own, two, none
        not_asked = _answer(client, application_id, 2, ["CDD"])  # optional
        review = client.get(f"/api/applications/{application_id}/review").json()
        blocked = _authorize(client, application_id).json()["detail"]
        stored = _answers(engine)
        retried = _answer(client, application_id, 3, REFUSE)

    assert (refused, not_asked, stored) == (422, 409, [])
    assert [c["options"] for c in review["choices"]] == [None, None]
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
                answered.append(_answer(other, application_id, 3, REFUSE))

    backend = Chrome(_page(PICKS), REVIEWED, _page(PICKS), REVIEWED, during=during)

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        client.post(f"/api/applications/{application_id}/fill-again")
        _fills(client)

    assert answered == [204]
    assert [c["options"] for c in _get(engine, application_id).fill_choices or []] == [
        None, REFUSE]  # the run's blank pick does not erase the answer  # fmt: skip
    assert _answers(engine) == [(CONSENT["label"], REFUSE)]


def test_an_answer_given_during_a_fill_blocks_until_a_fill_puts_it_on_the_page(
    tmp_path: Path, engine: Engine
):
    application_id = _asking(engine)
    opening = opens_its_tab(engine)

    def during(settings: Path) -> None:  # answered while the agent fills: the page never got it
        opening(settings)
        if len(backend.hooks) == 2:
            with _client(tmp_path, Chrome()) as other:
                _answer(other, application_id, 3, REFUSE)

    # The page shows a default for the consent, which no fact settles.
    backend = Chrome(_page(PICKS, "J'accepte"), REVIEWED, _page(PICKS, "J'accepte"), REVIEWED,
                     during=during)  # fmt: skip

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        client.post(f"/api/applications/{application_id}/fill-again")
        _fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        refused = _authorize(client, application_id)

    assert [p["field"] for p in review["problems"]] == [CONSENT["label"]]
    assert (refused.status_code, refused.json()["detail"]) == (409, "validation_required_empty")


def test_answering_again_once_authorized_ends_the_send_authorization(
    tmp_path: Path, engine: Engine
):
    application_id = _asking(engine)
    backend = Chrome(_page(PICKS), REVIEWED, _page({"2": BLANK}, REFUSE[0]), REVIEWED,
                     during=opens_its_tab(engine))  # fmt: skip

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        _answer(client, application_id, 3, REFUSE)
        client.post(f"/api/applications/{application_id}/fill-again")
        _fills(client)
        authorized = _authorize(client, application_id).status_code
        changed = _answer(client, application_id, 3, ["J'accepte"])  # the page shows REFUSE
        review = client.get(f"/api/applications/{application_id}/review").json()

    assert (authorized, changed) == (204, 204)
    assert _get(engine, application_id).send_authorized_at is None
    assert review["send_authorized"] is False
