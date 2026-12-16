"""Filling enters a phone number without its country code when the form has a field for it."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from demo_profile import profile_without_cv_sources
from sqlalchemy import Engine
from test_filling import (  # type: ignore[import-not-found]
    CONTRACT,
    _application,  # pyright: ignore[reportPrivateUsage]
    _field,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _planned,  # pyright: ignore[reportPrivateUsage]
)

from applai.agents import AgentRunner, FakeBackend
from applai.database import open_database
from applai.form.filling import FillAction, by_code, choice_fields, plan_fill
from applai.profile import Profile, load_profile

DIAL = _field("Indicatif de pays", "select", ["Allemagne (+49)", "France (+33)", "Réunion (+262)"])
PHONE = _field("Nº de téléphone", "phone")
NATIONAL = "6 00 00 00 00"


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    (tmp_path / "profile.yaml").write_text(f"{profile_without_cv_sources()}\n")
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    engine = open_database(data_dir)
    yield engine
    engine.dispose()


def _dump(plan: list[FillAction]) -> list[dict[str, Any]]:  # as stored on the application
    return [action.model_dump() for action in plan]


def _planned_by_code(fields: list[dict[str, Any]], profile: Profile) -> list[dict[str, Any]]:
    return _dump(by_code(fields, {}, profile, cv=False))


def _plan(profile: Profile, *fields: dict[str, Any]) -> dict[int, tuple[str, Any]]:
    return {a.field: (a.kind, a.value) for a in by_code(list(fields), {}, profile, cv=False)}


def test_a_phone_field_beside_a_country_code_select_gets_the_number_without_its_country_code(
    data_dir: Path,
):
    profile = load_profile(data_dir)
    fields = [DIAL, PHONE]

    assert _plan(profile, *fields) == {0: ("choose", ["France (+33)"]), 1: ("fill", NATIONAL)}
    assert choice_fields(fields, _planned_by_code(fields, profile)) == []


@pytest.mark.parametrize(
    "label",
    ["Country Phone Code", "Country code", "Dialing code", "Dialling code", "Phone code",
     "Indicatif téléphonique"],
)  # fmt: skip
def test_a_country_code_select_is_recognised_by_its_label(data_dir: Path, label: str):
    select = _field(label, "select", ["France (+33)"])

    assert _plan(load_profile(data_dir), select, _field("Phone number", "text")) == {
        0: ("choose", ["France (+33)"]),
        1: ("fill", NATIONAL),
    }


@pytest.mark.parametrize("kind", ["text", "phone"])
@pytest.mark.parametrize("label", ["Phone Extension", "Extension", "Poste", "Ext."])
def test_an_extension_field_beside_the_phone_stays_empty(data_dir: Path, kind: str, label: str):
    fields = [
        _field("Country Phone Code", "select", ["France (+33)"]),
        _field("Phone Device Type", "select", ["Mobile Phone", "Landline"]),
        _field("Phone Number", "text"),
        _field(label, kind),
    ]

    assert _plan(load_profile(data_dir), *fields) == {
        0: ("choose", ["France (+33)"]),
        2: ("fill", NATIONAL),
    }


def test_a_phone_field_alone_still_gets_the_whole_number(data_dir: Path):
    profile = load_profile(data_dir)

    assert _plan(profile, _field("Téléphone", "phone")) == {0: ("fill", profile.identity.phone)}


def test_a_country_code_select_with_no_option_for_the_country_is_left_to_the_form_filler(
    data_dir: Path,
):
    options = ["Allemagne (+49)", "Belgique (+32)", "Gabon (+331)"]  # +331 is not +33
    fields = [_field("Indicatif de pays", "select", options), PHONE]
    plan = by_code(fields, {}, load_profile(data_dir), cv=False)

    assert [(a.field, a.kind, a.value) for a in plan] == [(1, "fill", NATIONAL)]
    assert choice_fields(fields, _dump(plan)) == [0]


def test_a_country_code_select_with_two_options_for_the_country_is_left_to_the_form_filler(
    data_dir: Path,
):
    fields = [_field("Indicatif de pays", "select", ["France (+33)", "Monaco (+33)"]), PHONE]
    plan = by_code(fields, {}, load_profile(data_dir), cv=False)

    assert [(a.field, a.value) for a in plan] == [(1, NATIONAL)]
    assert choice_fields(fields, _dump(plan)) == [0]


def test_a_country_code_select_on_another_page_than_the_phone_leaves_the_phone_whole(
    data_dir: Path,
):
    profile = load_profile(data_dir)
    fields = [{**DIAL, "page": 1}, {**PHONE, "page": 2}]

    assert _plan(profile, *fields) == {1: ("fill", profile.identity.phone)}
    assert choice_fields(fields, _planned_by_code(fields, profile)) == [0]


def test_a_country_code_select_on_the_phones_page_is_planned_with_it(data_dir: Path):
    fields = [{**_field("Prénom", "text"), "page": 1}, {**DIAL, "page": 2}, {**PHONE, "page": 2}]

    assert _plan(load_profile(data_dir), *fields) == {
        0: ("fill", "Jeanne"),
        1: ("choose", ["France (+33)"]),
        2: ("fill", NATIONAL),
    }


def test_a_phone_the_profile_writes_without_a_country_code_is_entered_whole(data_dir: Path):
    profile = load_profile(data_dir)
    local = profile.model_copy(
        update={"identity": profile.identity.model_copy(update={"phone": "06 00 00 00 00"})}
    )

    assert _plan(local, DIAL, PHONE) == {1: ("fill", "06 00 00 00 00")}


def test_the_stored_plan_holds_the_country_code_choice_and_the_form_filler_skips_it(
    data_dir: Path, engine: Engine
):
    fields = [DIAL, PHONE, CONTRACT]
    application_id = _application(engine, fields)

    plan_fill(
        AgentRunner(FakeBackend([])), engine, data_dir, application_id, load_profile(data_dir)
    )

    stored = _get(engine, application_id)
    assert _planned(engine, application_id) == {
        0: ("choose", ["France (+33)"]),
        1: ("fill", NATIONAL),
    }
    assert choice_fields(stored.fields_to_fill, stored.fill_plan or []) == [2]
