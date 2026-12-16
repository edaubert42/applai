"""A required street field with no source in the profile is asked in Review: the candidate's
answer fills it on « Remplir à nouveau » and is kept as a base answer the next forms get; in the
real app, the models mocked, the hook real."""

import json
from pathlib import Path
from typing import Any

import yaml
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_form_filler import (  # type: ignore[import-not-found]
    _NOW,  # pyright: ignore[reportPrivateUsage]
    FILLED,
    NAME,
    Chrome,
    _application,  # pyright: ignore[reportPrivateUsage]
    _client,  # pyright: ignore[reportPrivateUsage]
    _filled,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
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
from applai.models import StreetAnswer

STREET: dict[str, Any] = {"label": "Street Name and Type", "type": "text", "required": True,
                          "options": []}  # fmt: skip
MINE = "12 rue de l'Exemple"


def _page(street: str | None = None) -> AgentResult:
    """The form_filler's run: the page shows the street once filled, or empty."""
    shown = [*FILLED, {"field": 2, "value": street, "file": None, "unfilled": None}]
    output = {"fields": shown, "error": None, "unread_fields": []}
    return _filled().model_copy(update={"output": output})


def _asking(engine: Engine, street: dict[str, Any] = STREET) -> int:
    """An application planned for the fictional Exemple Pharma's form."""
    return _application(engine, state="answers_checked", form_fields=[NAME, CV, street],
                        read_in_chrome_at=_NOW)  # fmt: skip


def _answer(client: TestClient, application_id: int, value: str) -> int:
    return client.post(f"/api/applications/{application_id}/street",
                       json={"value": value}).status_code  # fmt: skip


def _kept(engine: Engine) -> list[str]:
    with Session(engine) as session:
        return [a.value for a in session.scalars(select(StreetAnswer))]


def _asked(client: TestClient, application_id: int) -> list[int]:
    review = client.get(f"/api/applications/{application_id}/review").json()
    return [f["field"] for f in review["fields"] if f["asked"]]


def _streets(backend: Chrome, run: int) -> list[dict[str, Any]]:
    """The fill actions on field 2 the form_filler's run was sent."""
    return [a for a in json.loads(backend.specs[run].input)["actions"] if a["field"] == 2]


def test_a_required_street_with_no_source_is_asked_in_review_once_and_blocks(
    tmp_path: Path, engine: Engine
):
    application_id = _asking(engine)
    backend = Chrome(_page(), REVIEWED, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        refused = _authorize(client, application_id)

    assert [f["asked"] for f in review["fields"]] == [False, False, True]
    assert [p["field"] for p in review["problems"]] == [STREET["label"]]
    assert (refused.status_code, refused.json()["detail"]) == (409, "validation_required_empty")
    assert _streets(backend, 0) == []  # nothing in the profile to put there


def test_the_answer_fills_the_field_on_fill_again_and_is_asked_no_more(
    tmp_path: Path, engine: Engine
):
    application_id = _asking(engine)
    backend = Chrome(_page(), REVIEWED, _page(MINE), REVIEWED, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        answered = _answer(client, application_id, f"  {MINE} ")
        still = _asked(client, application_id)  # the page does not have it yet
        again = client.post(f"/api/applications/{application_id}/fill-again").status_code
        _fills(client)
        asked = _asked(client, application_id)
        authorized = _authorize(client, application_id).status_code

    assert (answered, still, again) == (204, [2], 204)
    assert _streets(backend, 2) == [
        {"field": 2, "label": STREET["label"], "kind": "fill", "value": MINE}
    ]
    assert (asked, authorized, _kept(engine)) == ([], 204, [MINE])


def test_the_answer_is_kept_and_fills_the_next_form_without_asking_again(
    tmp_path: Path, engine: Engine
):
    first = _asking(engine)
    other = _asking(engine, {**STREET, "label": "Address Line 1"})
    backend = Chrome(_page(), REVIEWED, _page(MINE), REVIEWED, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, first)
        _fills(client)
        _answer(client, first, "1 impasse du Test")
        _answer(client, first, MINE)  # answered again: the answer kept is replaced
        _plan(client, other)
        _fills(client)
        asked = _asked(client, other)

    assert _kept(engine) == [MINE]
    assert _streets(backend, 2) == [
        {"field": 2, "label": "Address Line 1", "kind": "fill", "value": MINE}
    ]
    assert asked == []


def test_a_profile_street_is_the_source_and_nothing_is_asked(tmp_path: Path, engine: Engine):
    path = tmp_path / "profile.yaml"
    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    written["identity"]["street"] = "1 rue du Profil"
    path.write_text(yaml.safe_dump(written, allow_unicode=True, sort_keys=False), encoding="utf-8")
    application_id = _asking(engine)
    backend = Chrome(_page(), REVIEWED, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        asked = _asked(client, application_id)
        refused = _answer(client, application_id, MINE)

    assert (asked, refused, _kept(engine)) == ([], 409, [])
    assert _streets(backend, 0)[0]["value"] == "1 rue du Profil"


def test_a_refused_answer_keeps_nothing_leaves_the_field_asked_and_a_retry_keeps_it_once(
    tmp_path: Path, engine: Engine
):
    application_id = _asking(engine)
    optional = _asking(engine, {**STREET, "required": False})
    backend = Chrome(_page(), REVIEWED, _page(), REVIEWED, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _plan(client, optional)
        _fills(client)
        blank = _answer(client, application_id, "   ")
        too_long = _answer(client, application_id, "x" * 300)
        not_asked = _answer(client, optional, MINE)  # optional: nobody asks it
        unknown = _answer(client, application_id + 100, MINE)
        asked, blocked = _asked(client, application_id), _authorize(client, application_id)
        stored = _kept(engine)
        retried = [_answer(client, application_id, MINE) for _ in range(2)]

    assert (blank, too_long, not_asked, unknown, stored) == (422, 422, 409, 404, [])
    assert (asked, blocked.json()["detail"]) == ([2], "validation_required_empty")
    assert (retried, _kept(engine)) == ([204, 204], [MINE])


def test_an_answer_given_while_the_form_is_filled_again_is_kept(tmp_path: Path, engine: Engine):
    application_id = _asking(engine)
    answered: list[int] = []
    opening = opens_its_tab(engine)

    def during(settings: Path) -> None:  # the candidate answers while the agent fills
        opening(settings)
        if len(backend.hooks) == 2:
            with _client(tmp_path, Chrome()) as other:
                answered.append(_answer(other, application_id, MINE))

    backend = Chrome(_page(), REVIEWED, _page(), REVIEWED, during=during)

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        client.post(f"/api/applications/{application_id}/fill-again")
        _fills(client)
        asked = _asked(client, application_id)

    assert (answered, _kept(engine), asked) == ([204], [MINE], [2])  # the page never got it
