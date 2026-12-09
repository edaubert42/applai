import json
import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import (
    AgentError,
    AgentResult,
    AgentRunner,
    ClaudeCLI,
    FailureKind,
    FakeBackend,
    Usage,
)
from applai.app import create_app
from applai.database import open_database
from applai.models import AgentRun, Offer, StateChange, Triage
from applai.profile import Diffusion, Fact, FactStatus, Profile, load_profile
from applai.review import View, cards
from applai.triage import (
    CARD_SCHEMA,
    READ_FIELDS,
    TRIAGE_MODEL,
    TriageError,
    triage_offer,
    triage_spec,
)

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
TITLE = "Data engineer"
COMPANY = "Pivoine Analytics"
DESCRIPTION = (
    "Pivoine Analytics aide les réseaux de bibliothèques à suivre leurs prêts."
    " Poste basé à Paris 11e, deux jours de télétravail par semaine. CDI."
    " Vous construirez nos pipelines de données en Python et SQL. Trois ans d'expérience."
)
CARD: dict[str, Any] = {
    "score": 78,
    "tags": {
        "location": {"text": "Paris 11e", "verdict": "+"},
        "work_mode": {"text": "Hybride, 2 jours de télétravail", "verdict": "+"},
        "contract": {"text": "CDI", "verdict": "+"},
        "experience": {"text": "3 ans", "verdict": "+"},
        "salary": {"text": "Non précisé", "verdict": "?"},
    },
    "about": "Pivoine Analytics aide les réseaux de bibliothèques à suivre leurs prêts.",
    "mission": ["Construire les pipelines de données", "Écrire du Python et du SQL"],
    "pros": ["Data engineering au cœur du poste", "CDI"],
    "cons": [{"text": "Salaire non précisé", "verdict": "?"}],
    "fixed_term_months": None,
    "work_mode": None,
    "years_required": None,
    "contract": None,
    "seniority": None,
    "hands_on": None,
}
NOT_STORED = ("fixed_term_months", "seniority", "hands_on", *READ_FIELDS)  # not in the table
STORED = {name: value for name, value in CARD.items() if name not in NOT_STORED}


def _result(output: dict[str, Any]) -> AgentResult:
    usage = Usage(model=TRIAGE_MODEL, duration_ms=1200, input_tokens=900, output_tokens=300)
    return AgentResult(output=output, usage=usage.model_copy(update={"cost_usd": 0.004}))


def _without(card: dict[str, Any], tag: str) -> dict[str, Any]:
    tags = {name: value for name, value in card["tags"].items() if name != tag}
    return card | {"tags": tags}


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = open_database(tmp_path)
    yield engine
    engine.dispose()


@pytest.fixture
def profile() -> Profile:
    return load_profile(DEMO_DIR)


def _offer(engine: Engine, description: str | None = DESCRIPTION, **fields: object) -> int:
    with Session(engine) as session:
        offer = Offer(
            user_id=1,
            url="https://jobs.example.org/pivoine-analytics/data-engineer",
            title=TITLE,
            company=COMPANY,
            description=description,
            state="described",  # put there directly to set up the case
            **fields,
        )
        session.add(offer)
        session.commit()
        return offer.id


def _state(engine: Engine, offer_id: int) -> str:
    with Session(engine) as session:
        return session.get_one(Offer, offer_id).state


def _runs(engine: Engine) -> list[AgentRun]:
    with Session(engine, expire_on_commit=False) as session:
        return list(session.scalars(select(AgentRun)))


def _triages(engine: Engine) -> list[Triage]:
    with Session(engine, expire_on_commit=False) as session:
        return list(session.scalars(select(Triage)))


def test_a_described_offer_gets_its_stored_card_and_moves_to_triaged(
    engine: Engine, profile: Profile
):
    offer_id = _offer(engine)
    backend = FakeBackend([_result(CARD)])

    triage_offer(AgentRunner(backend), engine, offer_id, profile)

    [run] = _runs(engine)
    [stored] = _triages(engine)
    assert (stored.offer_id, stored.user_id, stored.agent_run_id) == (offer_id, 1, run.id)
    assert (run.agent, run.outcome) == ("triage", "ok")
    assert stored.card() == STORED
    assert _state(engine, offer_id) == "triaged"
    with Session(engine) as session:
        change = session.scalars(select(StateChange)).one()
        assert (change.from_state, change.to_state, change.actor) == (
            "described",
            "triaged",
            "triage",
        )
    [spec] = backend.specs
    assert spec.model == TRIAGE_MODEL == "claude-haiku-5-5"
    sent = json.loads(spec.input)
    assert sent["offer"] == {"title": TITLE, "company": COMPANY, "description": DESCRIPTION}
    assert sent["targets"] == profile.targets.model_dump(mode="json", exclude_none=True)
    assert "fixed_term_min_months" not in sent["targets"]  # unset in the demo profile
    assert [fact["id"] for fact in sent["facts"]] == ["F1", "F2", "F3"]
    forbidden = [fact.text for fact in profile.facts if fact.status == FactStatus.FORBIDDEN]
    assert forbidden
    for text in forbidden:
        assert text not in spec.input
        assert text not in spec.system_prompt


@pytest.mark.parametrize(
    "output",
    [
        pytest.param(_without(CARD, "salary"), id="missing tag"),
        pytest.param(CARD | {"pros": [f"Atout {n}" for n in range(6)]}, id="6 pros"),
        pytest.param(CARD | {"score": 120}, id="score 120"),
        pytest.param(CARD | {"work_mode": "partiel"}, id="unknown work mode"),
        pytest.param(CARD | {"years_required": -1}, id="negative years"),
    ],
)
def test_a_card_outside_the_schema_is_refused_and_the_offer_stays_described(
    engine: Engine, profile: Profile, output: dict[str, Any]
):
    offer_id = _offer(engine)

    with pytest.raises(AgentError) as raised:
        triage_offer(AgentRunner(FakeBackend([_result(output)])), engine, offer_id, profile)

    assert raised.value.kind is FailureKind.SCHEMA_MISMATCH
    assert _state(engine, offer_id) == "described"
    assert _triages(engine) == []
    [run] = _runs(engine)
    assert (run.offer_id, run.outcome) == (offer_id, "schema_mismatch")


@pytest.mark.parametrize("description", [None, "  "])
def test_an_offer_without_a_description_is_refused_before_any_model_call(
    engine: Engine, profile: Profile, description: str | None
):
    offer_id = _offer(engine, description)
    backend = FakeBackend([_result(CARD)])

    with pytest.raises(TriageError):
        triage_offer(AgentRunner(backend), engine, offer_id, profile)

    assert backend.specs == []
    assert _state(engine, offer_id) == "described"
    assert _triages(engine) == []
    [run] = _runs(engine)
    assert (run.offer_id, run.agent, run.effort, run.outcome) == (
        offer_id,
        "triage",
        None,
        "no_description",
    )


def test_an_offer_already_triaged_is_refused_before_any_model_call(
    engine: Engine, profile: Profile
):
    offer_id = _offer(engine)
    runner = AgentRunner(FakeBackend([_result(CARD), _result(CARD)]))
    triage_offer(runner, engine, offer_id, profile)

    with pytest.raises(TriageError):
        triage_offer(runner, engine, offer_id, profile)

    assert len(_runs(engine)) == len(_triages(engine)) == 1


def test_a_triage_that_failed_or_crashed_does_not_block_its_offer(engine: Engine, profile: Profile):
    offer_id = _offer(engine)
    crash = RuntimeError("the run crashed")
    backend = FakeBackend([_result(_without(CARD, "salary")), crash, _result(CARD)])
    runner = AgentRunner(backend)

    with pytest.raises(AgentError):
        triage_offer(runner, engine, offer_id, profile)
    with pytest.raises(RuntimeError):
        triage_offer(runner, engine, offer_id, profile)
    triage_offer(runner, engine, offer_id, profile)

    assert len(backend.specs) == 3
    assert [run.outcome for run in _runs(engine)] == ["schema_mismatch", "unexpected", "ok"]
    assert _state(engine, offer_id) == "triaged"


def test_only_validated_facts_whose_diffusion_is_not_never_reach_the_prompt(profile: Profile):
    def fact(id: str, status: FactStatus, diffusion: Diffusion) -> Fact:
        return Fact(
            id=id, text=f"Fait {id}, {status} et {diffusion}.", status=status, diffusion=diffusion
        )

    facts = (
        fact("F1", FactStatus.VALIDATED, Diffusion.ANYWHERE),
        fact("F2", FactStatus.VALIDATED, Diffusion.APPLICATIONS_ONLY),
        fact("F3", FactStatus.VALIDATED, Diffusion.NEVER),
        fact("F4", FactStatus.TO_CONFIRM, Diffusion.ANYWHERE),
        fact("F5", FactStatus.FORBIDDEN, Diffusion.NEVER),
    )

    spec = triage_spec(TITLE, COMPANY, DESCRIPTION, profile.model_copy(update={"facts": facts}))

    assert json.loads(spec.input)["facts"] == [
        {"id": "F1", "text": facts[0].text},
        {"id": "F2", "text": facts[1].text},
    ]
    for left_out in facts[2:]:
        assert left_out.text not in spec.input + spec.system_prompt


def _with_locations(
    profile: Profile, locations: tuple[str, ...], stretch: tuple[str, ...]
) -> Profile:
    return profile.model_copy(
        update={
            "targets": profile.targets.model_copy(update={"locations": locations}),
            "triage": profile.triage.model_copy(update={"stretch_locations": stretch}),
        }
    )


def _location_rules(profile: Profile) -> list[str]:
    """The rules of the prompt's location section, each on one line."""
    prompt = triage_spec(TITLE, COMPANY, DESCRIPTION, profile).system_prompt
    section = prompt.split("\nLocation:\n", 1)[1].split("\n\n", 1)[0]
    return [" ".join(rule.split()) for rule in re.split(r"^- ", section, flags=re.M) if rule]


OTHER_PLACES = "Any other place is judged against the targets, as the other tags are."
STRETCH = "and the offer scores 70 or more only when everything else fits."


def test_the_demo_candidates_places_are_the_prompts_location_rules(profile: Profile):
    prompt = triage_spec(TITLE, COMPANY, DESCRIPTION, profile).system_prompt

    assert _location_rules(profile) == [
        'Lyon and Remote in France: the location is "+".',
        f'Saint-Étienne: the location is "\N{MINUS SIGN}", {STRETCH}',
        OTHER_PLACES,
    ]
    for elsewhere in ("Paris", "Couronne"):
        assert elsewhere not in prompt


# The location section the prompt hard-coded before #75, word for word.
HARD_CODED_RULES = """\
- Paris and the Petite Couronne (Hauts-de-Seine, Seine-Saint-Denis, Val-de-Marne), hybrid
  or on site: the location is "+".
- The Grande Couronne (Seine-et-Marne, Yvelines, Essonne, Val-d'Oise) or fully remote: the
  location is "\N{MINUS SIGN}", and the offer scores 70 or more only when everything else fits.
"""


def test_a_profile_in_paris_gives_the_rules_the_prompt_used_to_hard_code(profile: Profile):
    in_paris = _with_locations(profile, ("Paris", "Petite Couronne"), ("Grande Couronne",))
    prompt = triage_spec(TITLE, COMPANY, DESCRIPTION, in_paris).system_prompt

    assert f"\nLocation:\n{HARD_CODED_RULES}- {OTHER_PLACES}\n\n" in prompt


def test_a_profile_with_no_stretch_location_gives_no_minus_location_rule(profile: Profile):
    no_stretch = _with_locations(profile, ("Lyon",), ())

    assert _location_rules(no_stretch) == ['Lyon: the location is "+".', OTHER_PLACES]


PLACELESS = (
    "Pivoine Analytics aide les réseaux de bibliothèques à suivre leurs prêts."
    " Vous construirez nos pipelines de données en Python et SQL."
)


def _read(engine: Engine, offer_id: int) -> Offer:
    with Session(engine, expire_on_commit=False) as session:
        return session.get_one(Offer, offer_id)


def _changes(engine: Engine, offer_id: int) -> list[tuple[str | None, str, str]]:
    with Session(engine) as session:
        changes = session.scalars(select(StateChange).where(StateChange.offer_id == offer_id))
        return [(change.from_state, change.to_state, change.actor) for change in changes]


def _triage(engine: Engine, profile: Profile, card: dict[str, Any], **fields: object) -> int:
    """Store a described offer with fields and triage it with card as the agent's answer."""
    offer_id = _offer(engine, DESCRIPTION, **fields)
    triage_offer(AgentRunner(FakeBackend([_result(card)])), engine, offer_id, profile)
    return offer_id


def test_a_described_offer_is_sent_to_triage_with_the_place_its_page_gives(
    engine: Engine, profile: Profile
):
    offer_id = _offer(engine, PLACELESS, location="Paris", contract="CDI", years_required=2)
    backend = FakeBackend([_result(CARD)])

    triage_offer(AgentRunner(backend), engine, offer_id, profile)

    [spec] = backend.specs
    assert json.loads(spec.input)["offer"] == {
        "title": TITLE,
        "company": COMPANY,
        "description": PLACELESS,
        "location": "Paris",
        "contract": "CDI",
        "years_required": 2,
    }
    prompt = " ".join(spec.system_prompt.split())
    assert "come from the summary of the offer's page" in prompt
    assert "win over what the description says" in prompt


@pytest.mark.parametrize(
    ("contract", "state", "rule"),
    [
        ("TEMPORARY", "screened_out", "contract"),
        ("FULL_TIME, TEMPORARY", "screened_out", "contract"),
        ("FULL_TIME", "triaged", None),
    ],
)
def test_a_temporary_contract_is_screened_out_for_a_profile_without_fixed_term(
    engine: Engine, profile: Profile, contract: str, state: str, rule: str | None
):
    offer_id = _triage(engine, profile, CARD, contract=contract)

    offer = _read(engine, offer_id)
    assert (offer.state, offer.screened_rule) == (state, rule)


def _with_fixed_term(profile: Profile) -> Profile:
    contracts = (*profile.targets.contracts, "fixed_term")
    targets = profile.targets.model_copy(
        update={"contracts": contracts, "fixed_term_min_months": 6}
    )
    return profile.model_copy(update={"targets": targets})


def test_a_cdd_shorter_than_the_minimum_is_screened_out_by_watch_after_triage(
    engine: Engine, profile: Profile
):
    card = CARD | {"fixed_term_months": 3}
    offer_id = _triage(engine, _with_fixed_term(profile), card, contract="TEMPORARY")

    offer = _read(engine, offer_id)
    assert (offer.state, offer.screened_rule) == ("screened_out", "fixed_term")
    assert _changes(engine, offer_id) == [("described", "screened_out", "watch")]
    [stored] = _triages(engine)  # kept, so the candidate who rescues it reads its card
    assert stored.cons == [
        *CARD["cons"],
        {"text": "CDD de moins de 6 mois", "verdict": "\N{MINUS SIGN}"},
    ]


@pytest.mark.parametrize(
    ("months", "added"),
    [
        pytest.param(12, [], id="12 months"),
        pytest.param(6, [], id="6 months"),
        pytest.param(None, [{"text": "durée du CDD non précisée", "verdict": "?"}], id="unknown"),
    ],
)
def test_a_cdd_of_the_minimum_or_more_or_of_unknown_length_passes(
    engine: Engine, profile: Profile, months: int | None, added: list[dict[str, str]]
):
    card = CARD | {"fixed_term_months": months}
    offer_id = _triage(engine, _with_fixed_term(profile), card, contract="TEMPORARY")

    offer = _read(engine, offer_id)
    assert (offer.state, offer.screened_rule) == ("triaged", None)
    [stored] = _triages(engine)
    assert stored.cons == [*CARD["cons"], *added]


def test_the_cdd_con_code_adds_keeps_a_full_card_at_five_cons(engine: Engine, profile: Profile):
    cons = [{"text": f"Doute {n}", "verdict": "?"} for n in range(1, 6)]
    card = CARD | {"cons": cons, "fixed_term_months": 3}
    _triage(engine, _with_fixed_term(profile), card, contract="TEMPORARY")

    [stored] = _triages(engine)
    assert stored.cons == [
        *cons[:4],
        {"text": "CDD de moins de 6 mois", "verdict": "\N{MINUS SIGN}"},
    ]


def test_an_offer_without_salary_is_not_screened_out_and_its_salary_tag_is_unknown(
    engine: Engine, profile: Profile
):
    offer_id = _offer(engine, location="Lyon", contract="CDI", salary=None)
    backend = FakeBackend([_result(CARD)])

    triage_offer(AgentRunner(backend), engine, offer_id, profile)

    [spec] = backend.specs
    assert "salary" not in json.loads(spec.input)["offer"]
    assert _read(engine, offer_id).state == "triaged"
    # The salary tag is the agent's answer, which a fake cannot prove; what code owes it is
    # the instruction, and the bench measures the answer.
    assert '"?" when the offer does not say' in re.sub(r"\s+", " ", spec.system_prompt)


def _lenient(profile: Profile) -> Profile:
    """The demo profile, setting aside no offer for its years."""
    triage = profile.triage.model_copy(update={"max_years_required": 99})
    return profile.model_copy(update={"triage": triage})


@pytest.mark.parametrize(
    ("page_mode", "mode"),
    [
        pytest.param(None, "hybrid", id="page gave none"),
        pytest.param("remote", "remote", id="page"),
    ],
)
def test_the_work_mode_triage_reads_fills_only_what_the_page_left_empty(
    engine: Engine, profile: Profile, page_mode: str | None, mode: str
):
    offer_id = _triage(engine, profile, CARD | {"work_mode": "hybrid"}, work_mode=page_mode)

    assert _read(engine, offer_id).work_mode == mode


@pytest.mark.parametrize(
    ("page_years", "read", "years"),
    [
        pytest.param(None, 5, 5, id="page gave none"),
        pytest.param(1, 5, 5, id="the description's number wins over the page's"),
        pytest.param(2, None, 2, id="the card gave none"),
    ],
)
def test_the_years_triage_reads_from_the_description_win_over_the_pages(
    engine: Engine, profile: Profile, page_years: int | None, read: int | None, years: int
):
    offer_id = _triage(engine, _lenient(profile), CARD | {"years_required": read},
                       years_required=page_years)  # fmt: skip

    assert _read(engine, offer_id).years_required == years


def test_an_offer_whose_page_gives_1_year_and_its_text_5_is_screened_out_on_5(
    engine: Engine, profile: Profile
):
    offer_id = _triage(engine, profile, CARD | {"years_required": 5}, years_required=1)

    offer = _read(engine, offer_id)
    assert (offer.state, offer.screened_rule, offer.years_required) == ("screened_out", "years", 5)


@pytest.mark.parametrize(
    ("years", "state", "rule", "actor"),
    [
        pytest.param(5, "screened_out", "years", "watch", id="5 years"),
        pytest.param(None, "triaged", None, "triage", id="unknown"),
    ],
)
def test_an_offer_triage_reads_above_the_maximum_years_is_screened_out_by_watch(
    engine: Engine, profile: Profile, years: int | None, state: str, rule: str | None, actor: str
):
    assert profile.triage.max_years_required == 3
    offer_id = _triage(engine, profile, CARD | {"years_required": years})

    offer = _read(engine, offer_id)
    assert (offer.state, offer.screened_rule) == (state, rule)
    assert _changes(engine, offer_id) == [("described", state, actor)]
    assert len(_triages(engine)) == 1  # kept, so the candidate who rescues it reads its card


@pytest.mark.parametrize(
    ("source", "stored"),
    [pytest.param(None, "cdi", id="source gave none"), pytest.param("CDD", "CDD", id="source")],
)
def test_the_contract_triage_reads_fills_only_what_the_source_left_empty(
    engine: Engine, profile: Profile, source: str | None, stored: str
):
    offer_id = _triage(engine, _with_fixed_term(profile), CARD | {"contract": "cdi"},
                       contract=source)  # fmt: skip

    assert _read(engine, offer_id).contract == stored


def test_a_contract_triage_reads_shows_on_the_review_card(engine: Engine, profile: Profile):
    offer_id = _triage(engine, profile, CARD | {"contract": "cdi"})

    with Session(engine) as session:
        [card] = cards(session, 1, View.TO_REVIEW, min_score=0)
    assert (card.id, card.contract_type) == (offer_id, "permanent")


@pytest.mark.parametrize(
    ("contract", "state", "rule"),
    [
        ("stage", "screened_out", "contract"),
        ("alternance", "screened_out", "contract"),
        ("cdd", "screened_out", "contract"),
        ("freelance", "triaged", None),
        ("cdi", "triaged", None),
        (None, "triaged", None),
    ],
)
def test_the_offer_is_screened_again_on_the_contract_triage_reads(
    engine: Engine, profile: Profile, contract: str | None, state: str, rule: str | None
):
    assert profile.targets.contracts == ("permanent", "freelance")
    offer_id = _triage(engine, profile, CARD | {"contract": contract})

    offer = _read(engine, offer_id)
    assert (offer.state, offer.screened_rule) == (state, rule)


def test_a_cdd_triage_reads_of_unknown_length_gets_the_con_code_adds(
    engine: Engine, profile: Profile
):
    _triage(engine, _with_fixed_term(profile), CARD | {"contract": "cdd"})

    [stored] = _triages(engine)
    assert stored.cons == [*CARD["cons"], {"text": "durée du CDD non précisée", "verdict": "?"}]


def test_a_contract_outside_the_five_words_is_refused_and_nothing_is_stored(
    engine: Engine, profile: Profile
):
    offer_id = _offer(engine)
    backend = FakeBackend([_result(CARD | {"contract": "temps plein"})])

    with pytest.raises(AgentError):
        triage_offer(AgentRunner(backend), engine, offer_id, profile)

    assert (_state(engine, offer_id), _read(engine, offer_id).contract) == ("described", None)
    assert _triages(engine) == []


def test_the_prompt_says_how_to_read_the_contract_from_the_text(profile: Profile):
    prompt = " ".join(triage_spec(TITLE, COMPANY, DESCRIPTION, profile).system_prompt.split())

    assert '"cdi", "cdd", "stage", "alternance" or "freelance"' in prompt
    assert '« Contrat à durée indéterminée » is "cdi"' in prompt
    assert "« contrat d'apprentissage » or « contrat de professionnalisation » is" in prompt
    assert "« temps plein » alone says nothing" in prompt


def test_the_prompt_says_how_to_read_the_years_from_the_text(profile: Profile):
    prompt = " ".join(triage_spec(TITLE, COMPANY, DESCRIPTION, profile).system_prompt.split())

    assert '"3 à 5 ans" is 3' in prompt
    assert '"5 ans et plus" is 5' in prompt
    assert '"junior", "senior" or "confirmé"' in prompt
    assert "a number the description writes wins over years_required in the summary" in prompt


def test_the_prompt_says_how_to_read_the_seniority_sought(profile: Profile):
    prompt = " ".join(triage_spec(TITLE, COMPANY, DESCRIPTION, profile).system_prompt.split())

    assert '"senior", "confirmed" or "junior"' in prompt
    assert '« profil confirmé » or « niveau : confirmé » is "confirmed"' in prompt
    assert '« Senior (5 à 10 ans) » is "senior"' in prompt
    assert '« débutant accepté » is "junior"' in prompt
    assert "A senior colleague or manager named in the text is not the profile sought" in prompt


@pytest.mark.parametrize(
    ("seniority", "state", "rule", "actor"),
    [
        ("senior", "screened_out", "seniority", "watch"),
        ("confirmed", "screened_out", "seniority", "watch"),
        ("junior", "triaged", None, "triage"),
        (None, "triaged", None, "triage"),
    ],
)
def test_an_offer_seeking_a_senior_or_confirmed_profile_is_screened_out_by_watch(
    engine: Engine,
    profile: Profile,
    seniority: str | None,
    state: str,
    rule: str | None,
    actor: str,
):
    offer_id = _triage(engine, profile, CARD | {"seniority": seniority})

    offer = _read(engine, offer_id)
    assert (offer.state, offer.screened_rule) == (state, rule)
    assert _changes(engine, offer_id) == [("described", state, actor)]
    assert len(_triages(engine)) == 1  # kept, so the candidate who rescues it reads its card


def test_a_seniority_outside_the_three_words_is_refused_and_a_retry_triages_the_offer(
    engine: Engine, profile: Profile
):
    offer_id = _offer(engine)
    backend = FakeBackend([_result(CARD | {"seniority": "expert"}), _result(CARD)])

    with pytest.raises(AgentError):
        triage_offer(AgentRunner(backend), engine, offer_id, profile)

    assert (_state(engine, offer_id), _triages(engine)) == ("described", [])
    assert [run.outcome for run in _runs(engine)] == ["schema_mismatch"]  # seen by the owner
    triage_offer(AgentRunner(backend), engine, offer_id, profile)
    assert (_state(engine, offer_id), len(_triages(engine))) == ("triaged", 1)


def test_the_card_and_the_prompt_define_whether_the_person_hired_builds(profile: Profile):
    prompt = " ".join(triage_spec(TITLE, COMPANY, DESCRIPTION, profile).system_prompt.split())

    assert CARD_SCHEMA["properties"]["hands_on"] == {"enum": [True, False, None]}
    assert "hands_on" in CARD_SCHEMA["required"]
    assert "- hands_on: true when building is a real part of the missions" in prompt
    assert "code, agents, workflows, proofs of concept, prototypes that run" in prompt
    assert "a mission of its own, not one line among ten" in prompt
    assert "false when the person hired frames, prioritises and coordinates" in prompt
    assert "Mock-ups and specs are not building" in prompt
    assert "null when the description does not say" in prompt


def _hands_on_only(tmp_path: Path) -> Profile:
    """The demo profile, with triage.hands_on_only: true in its profile.yaml."""
    data_dir = tmp_path / "data"
    shutil.copytree(DEMO_DIR, data_dir)
    path = data_dir / "profile.yaml"
    text = path.read_text(encoding="utf-8")
    assert "  max_years_required: 3\n" in text
    text = text.replace("  max_years_required: 3\n", "  max_years_required: 3\n  hands_on_only: true\n")
    path.write_text(text, encoding="utf-8")
    return load_profile(data_dir)


@pytest.mark.parametrize(
    ("hands_on", "state", "rule", "actor"),
    [
        (False, "screened_out", "hands_on", "watch"),
        (True, "triaged", None, "triage"),
        (None, "triaged", None, "triage"),
    ],
)
def test_an_offer_that_only_manages_is_screened_out_for_a_hands_on_only_profile(
    engine: Engine,
    tmp_path: Path,
    hands_on: bool | None,
    state: str,
    rule: str | None,
    actor: str,
):
    offer_id = _triage(engine, _hands_on_only(tmp_path), CARD | {"hands_on": hands_on})

    offer = _read(engine, offer_id)
    assert (offer.state, offer.screened_rule) == (state, rule)
    assert _changes(engine, offer_id) == [("described", state, actor)]
    assert len(_triages(engine)) == 1  # kept, so the candidate who rescues it reads its card


def test_an_offer_that_only_manages_passes_for_a_profile_without_hands_on_only(
    engine: Engine, profile: Profile
):
    assert profile.triage.hands_on_only is False
    offer_id = _triage(engine, profile, CARD | {"hands_on": False})

    offer = _read(engine, offer_id)
    assert (offer.state, offer.screened_rule) == ("triaged", None)


def test_an_offer_set_aside_by_hands_on_shows_with_its_rule_and_can_be_rescued(
    engine: Engine, tmp_path: Path
):
    offer_id = _triage(engine, _hands_on_only(tmp_path), CARD | {"hands_on": False})
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend")

    with TestClient(app, base_url="http://127.0.0.1") as client:
        [card] = client.get("/api/review", params={"view": "screened_out"}).json()
        assert (card["id"], card["rule"], card["score"]) == (offer_id, "hands_on", CARD["score"])
        decision = {"decision": "interested"}
        assert client.post(f"/api/offers/{offer_id}/decision", json=decision).status_code == 201

    assert ("screened_out", "accepted", "candidate") in _changes(engine, offer_id)
    assert _state(engine, offer_id) == "accepted"


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(AgentError("triage", FailureKind.API_ERROR), id="failed run"),
        pytest.param(
            _result({name: value for name, value in CARD.items() if name != "hands_on"}),
            id="card without hands_on",
        ),
    ],
)
def test_a_failed_triage_sets_nothing_aside_and_a_retry_screens_the_offer(
    engine: Engine, tmp_path: Path, failure: AgentResult | AgentError
):
    profile = _hands_on_only(tmp_path)
    offer_id = _offer(engine)
    backend = FakeBackend([failure, _result(CARD | {"hands_on": False})])

    with pytest.raises(AgentError) as raised:
        triage_offer(AgentRunner(backend), engine, offer_id, profile)

    assert (_state(engine, offer_id), _triages(engine)) == ("described", [])
    assert [run.outcome for run in _runs(engine)] == [raised.value.kind]  # seen by the owner
    triage_offer(AgentRunner(backend), engine, offer_id, profile)
    assert (_read(engine, offer_id).screened_rule, len(_triages(engine))) == ("hands_on", 1)
    assert _changes(engine, offer_id) == [("described", "screened_out", "watch")]


@pytest.mark.usefixtures("logged_in_claude")
def test_the_real_triage_agent_writes_a_card_for_a_fictional_offer(
    engine: Engine, profile: Profile
):
    offer_id = _offer(engine)

    triage_offer(AgentRunner(ClaudeCLI()), engine, offer_id, profile)

    [stored] = _triages(engine)
    assert 0 <= stored.score <= 100
    assert set(stored.card()["tags"]) == set(CARD["tags"])
    assert _state(engine, offer_id) == "triaged"
