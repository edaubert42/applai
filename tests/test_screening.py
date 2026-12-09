import ast
import json
from collections.abc import Iterator
from itertools import count
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai import google, screening
from applai.database import open_database
from applai.models import Offer, StateChange
from applai.profile import Profile, load_profile
from applai.screening import screen_offer

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
_urls = count()


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = open_database(tmp_path)
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def profile() -> Profile:
    return load_profile(DEMO_DIR)


def _screen(engine: Engine, profile: Profile, **fields: object) -> Offer:
    """Store a fictional offer, screen it, and read it back from the database."""
    values: dict[str, object] = {
        "title": "Data engineer",
        "company": "Brindille Logistique",
        "contract": "CDI",
        "location": "Paris - 75",
        "work_mode": "onsite",
        "years_required": 2,
    } | fields
    with Session(engine) as session:
        offer = Offer(user_id=1, url=f"https://jobs.example.org/brindille/{next(_urls)}", **values)
        session.add(offer)
        session.commit()
        offer_id = offer.id
    with Session(engine) as session:
        offer = session.get_one(Offer, offer_id)
        screen_offer(session, offer, profile)
        session.commit()
    with Session(engine) as session:
        return session.get_one(Offer, offer_id)


@pytest.mark.parametrize(
    ("fields", "rule"),
    [
        ({"title": "Senior Data engineer"}, "title_word:Senior"),
        ({"title": "Lead data engineer H/F"}, "title_word:Lead"),
        ({"title": "Applied RESEARCH engineer"}, "title_word:Research"),
        ({"title": "Data Scientist junior"}, "title_word:Data Scientist"),
        ({"contract": "Stage"}, "contract"),
        ({"contract": "cdd"}, "contract"),
        ({"contract": "Alternance"}, "contract"),
        ({"contract": "TEMPORARY"}, "contract"),  # schema.org's employmentType
        ({"contract": "INTERN"}, "contract"),
        ({"years_required": 4}, "years"),
        ({"work_mode": "onsite", "location": "Lille 59000"}, "location"),
        ({"work_mode": "hybrid", "location": "69003 Lyon"}, "location"),
    ],
)
def test_an_offer_that_clearly_does_not_fit_is_screened_out_with_its_rule(
    engine: Engine, profile: Profile, fields: dict[str, object], rule: str
):
    offer = _screen(engine, profile, **fields)

    assert (offer.state, offer.screened_rule) == ("screened_out", rule)
    with Session(engine) as session:
        change = session.scalars(select(StateChange).where(StateChange.offer_id == offer.id)).one()
    assert (change.from_state, change.to_state, change.actor) == ("new", "screened_out", "watch")


@pytest.mark.parametrize(
    "location",
    [
        "Paris - 75",
        "Paris 8e",
        "75011",
        "Levallois-Perret",
        "92300 Levallois-Perret",
        "93100",
        "94200 Ivry-sur-Seine",
        "Évry-Courcouronnes",
        "evry courcouronnes",
        "Versailles",
        "95000",
    ],
)
def test_a_commune_of_ile_de_france_passes_found_by_postcode_or_by_name(
    engine: Engine, profile: Profile, location: str
):
    offer = _screen(engine, profile, location=location, work_mode="onsite")

    assert (offer.state, offer.screened_rule) == ("new", None)


def test_a_commune_of_the_grande_couronne_passes_and_is_noted(engine: Engine, profile: Profile):
    # The demo candidate lives in Lyon: this one stretches to the Grande Couronne.
    rules = profile.triage.model_copy(update={"stretch_locations": ("Grande Couronne",)})
    profile = profile.model_copy(update={"triage": rules})
    by_name = _screen(engine, profile, location="Versailles", work_mode="hybrid")
    by_postcode = _screen(engine, profile, location="91000", work_mode="hybrid")
    near = _screen(engine, profile, location="Paris - 75", work_mode="hybrid")

    assert [(o.state, o.screen_note) for o in (by_name, by_postcode, near)] == [
        ("new", "grande_couronne"),
        ("new", "grande_couronne"),
        ("new", None),
    ]


def test_a_fully_remote_offer_passes_wherever_it_is_and_is_noted(engine: Engine, profile: Profile):
    offer = _screen(engine, profile, work_mode="remote", location="Lille 59000")

    assert (offer.state, offer.screened_rule, offer.screen_note) == ("new", None, "remote")


@pytest.mark.parametrize(
    "unknown",
    [
        {"location": None},
        {"location": "Somewhere in France"},
        {"contract": None},
        {"contract": "Portage salarial"},
        {"contract": "FULL_TIME"},  # says nothing about the contract
        {"contract": "PART_TIME"},
        {"years_required": None},
        {"work_mode": None, "location": "Lille 59000"},
    ],
)
def test_an_offer_with_an_unknown_location_contract_or_years_passes(
    engine: Engine, profile: Profile, unknown: dict[str, object]
):
    offer = _screen(engine, profile, **unknown)

    assert (offer.state, offer.screened_rule) == ("new", None)


def test_a_contract_is_known_by_the_wording_of_the_source_case_and_accent_insensitive(
    engine: Engine, profile: Profile
):
    kept = [
        _screen(engine, profile, contract=wording)
        for wording in ("CDI", "cdi", "Freelance", "Indépendant", "INDEPENDANT", "CONTRACTOR")
    ]

    assert {o.state for o in kept} == {"new"}


def test_a_word_of_the_title_is_matched_whole_not_inside_another_word(
    engine: Engine, profile: Profile
):
    offer = _screen(engine, profile, title="Leadership coach assistant, researcher")

    assert offer.state == "new"


def test_years_up_to_the_maximum_pass(engine: Engine, profile: Profile):
    assert _screen(engine, profile, years_required=3).state == "new"


LOCALES = Path(__file__).parents[1] / "frontend" / "src" / "locales"


def _rule_codes(source: str) -> set[str]:
    """The rule codes a screening source can emit: what its rule functions return or assign."""
    tree = ast.parse(source)
    constants = {
        node.targets[0].id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    }
    codes: set[str] = set()

    def add(value: ast.expr | None) -> None:
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            codes.add(value.value)
        elif isinstance(value, ast.Name) and value.id in constants:
            codes.add(constants[value.id])
        elif isinstance(value, ast.JoinedStr):  # f"title_word:{word}": the code is the prefix
            first = value.values[0]
            assert isinstance(first, ast.Constant)
            codes.add(str(first.value).rstrip(":"))

    for function in tree.body:
        if isinstance(function, ast.FunctionDef) and function.name in {
            "_rule_against",
            "screen_triaged",
        }:
            for node in ast.walk(function):
                if isinstance(node, ast.Return) or (
                    isinstance(node, ast.Assign)
                    and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id == "rule"
                ):
                    add(node.value)
    return codes


def _without_key(source: str, messages: dict[str, str]) -> list[str]:
    return sorted(c for c in _rule_codes(source) if f"screened.rule.{c}" not in messages)


def _locale(language: str) -> dict[str, str]:
    return json.loads((LOCALES / f"{language}.json").read_text(encoding="utf-8"))


def _screening_source() -> str:
    return Path(screening.__file__).read_text(encoding="utf-8")


def _with_added_rule(source: str) -> str:
    return source.replace('return "years"', 'return "added_rule"', 1)


def test_a_rule_added_to_the_screening_without_a_key_in_en_fails_the_check():
    source = _with_added_rule(_screening_source())

    assert "added_rule" in _without_key(source, _locale("en"))


def test_a_key_in_en_but_missing_from_fr_fails_the_check():
    source = _with_added_rule(_screening_source())
    en = _locale("en") | {"screened.rule.added_rule": "added"}

    assert "added_rule" not in _without_key(source, en)
    assert "added_rule" in _without_key(source, _locale("fr"))


@pytest.mark.parametrize("language", ["en", "fr"])
def test_every_rule_code_the_screening_can_emit_has_a_key_in_each_locale(language: str):
    source = _screening_source()
    messages = _locale(language)

    assert {"contract", "years", "location", "fixed_term", "title_word", "already_sent"} <= (
        _rule_codes(source)
    )
    assert _without_key(source, messages) == []
    assert f"screened.rule.{google.BOARD_RULE}" in messages
