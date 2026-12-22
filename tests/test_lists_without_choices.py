"""The board's row, for « Relire le formulaire »: how many required lists were read without their
choices, and the read running. The real app and database; the models are mocked."""

from pathlib import Path
from typing import Any

import pytest
from chrome_reading import CV, NAME, Chrome, add_application, chrome_app, form_read
from chrome_reading import engine as engine  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine

pytestmark = pytest.mark.usefixtures("profile_with_cv")

type Field = dict[str, Any]


def _field(label: str, kind: str = "select", required: bool = True, *options: str) -> Field:
    return {"label": label, "type": kind, "required": required, "options": list(options)}


PHONE = _field("Téléphone", "phone")
DIAL = _field("Indicatif téléphonique")  # code answers it
YEARS = _field("Années d'expérience")
SHIFT = _field("Horaires souhaités", "radio")
OPTIONAL = _field("Comment nous avez-vous connus ?", required=False)
CONSENT = _field("J'accepte la politique de confidentialité", "checkbox")
FORM = [NAME, PHONE, DIAL, YEARS, SHIFT, OPTIONAL, CONSENT]


def _row(client: TestClient, application_id: int) -> dict[str, Any]:
    board = client.get("/api/applications").json()
    return next(row for rows in board.values() for row in rows if row["id"] == application_id)


def _client(tmp_path: Path, *results: Any) -> TestClient:
    return TestClient(chrome_app(tmp_path, Chrome(*results)), base_url="http://127.0.0.1")


@pytest.mark.parametrize(
    ("filled", "count"),
    [
        (None, 2),
        ([{"field": 3, "value": "0 à 2"}], 1),
        ([{"field": 3, "value": "0 à 2"}, {"field": 4, "value": "Jour"}], 0),
        ([{"field": 3, "value": ""}, {"field": 4, "value": "Choisir", "unfilled": "x"}], 2),
    ],
    ids=["never filled", "one shown", "both shown", "left empty"],
)
def test_a_row_counts_the_required_lists_read_without_choices_and_still_empty(
    tmp_path: Path, engine: Engine, filled: list[Field] | None, count: int
):
    application_id = add_application(engine, state="filled", form_fields=FORM, filled_fields=filled)

    with _client(tmp_path) as client:
        assert _row(client, application_id)["lists_without_choices"] == count


def test_the_last_fill_is_matched_to_the_field_read_past_an_added_block(
    tmp_path: Path, engine: Engine
):
    school = {**_field("École", "text"), "section": "Formation"}
    read, planned = [school, YEARS], [school, school, YEARS]
    shown = [{"field": 2, "value": "0 à 2"}]
    application_id = add_application(
        engine, state="filled", form_fields=read, fill_fields=planned, filled_fields=shown
    )

    with _client(tmp_path) as client:
        assert _row(client, application_id)["lists_without_choices"] == 0


def test_the_count_goes_once_the_new_read_has_the_choices(tmp_path: Path, engine: Engine):
    application_id = add_application(engine, state="drafted", form_fields=[NAME, CV, YEARS])
    read = form_read(NAME, CV, {**YEARS, "options": ["0 à 2", "3 à 5"]})

    with _client(tmp_path, read) as client:
        before = _row(client, application_id)["lists_without_choices"]
        client.post(f"/api/applications/{application_id}/read-again")
        after = _row(client, application_id)["lists_without_choices"]

    assert (before, after) == (1, 0)


def test_a_reviewed_row_says_the_form_is_read_as_soon_as_the_read_is_accepted(
    tmp_path: Path, engine: Engine
):
    application_id = add_application(engine, state="reviewed", form_fields=FORM)
    app = chrome_app(tmp_path, Chrome())

    with TestClient(app, base_url="http://127.0.0.1") as client:
        with app.state.watch.runner.lock("form_reader", application_id=application_id):
            waiting = _row(client, application_id)["running"]
        ended = _row(client, application_id)["running"]

    assert (waiting, ended) == ("form_reader", None)
