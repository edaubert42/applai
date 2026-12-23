"""Triage reads whether AI is the core of the job; a profile with triage.ai_core_only sets aside
an offer where it is not."""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from review_decisions import decide_offer
from scan_setup import CARD
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.cli import main
from applai.models import AgentRun, Offer, StateChange, Triage
from applai.offers.triage import (
    CARD_SCHEMA,
    CARD_VERSION,
    TRIAGE_MODEL,
    triage_offer,
    triage_spec,
)
from applai.profile import Profile, load_profile

LOCALES = Path(__file__).parents[1] / "frontend" / "src" / "locales"
TITLE, COMPANY = "Software Engineer Fullstack", "Brightlake"
DESCRIPTION = (
    "Brightlake builds web applications in React and Java for its clients,"
    " with an LLM to code faster."
)
WITHOUT_AI_CORE = {name: value for name, value in CARD.items() if name != "ai_core"}


def _result(output: dict[str, Any]) -> AgentResult:
    return AgentResult(output=output, usage=Usage(model=TRIAGE_MODEL, cost_usd=0.004))


@pytest.fixture
def profile(profiled_dir: Path) -> Profile:
    """The demo profile, which does not set triage.ai_core_only."""
    return load_profile(profiled_dir)


@pytest.fixture
def ai_core_only(profiled_dir: Path) -> Profile:
    """The demo profile with triage.ai_core_only: true in its profile.yaml."""
    path = profiled_dir / "profile.yaml"
    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    written["triage"]["ai_core_only"] = True
    path.write_text(yaml.safe_dump(written, allow_unicode=True), encoding="utf-8")
    return load_profile(profiled_dir)


def _described(engine: Engine) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url="https://jobs.example.org/brightlake/fullstack",
            title=TITLE,
            company=COMPANY,
            description=DESCRIPTION,
            state="described",  # put there directly to set up the case
        )
        session.add(offer)
        session.flush()
        return offer.id


def _triaged(engine: Engine, profile: Profile, ai_core: bool | None) -> int:
    """A described offer, triaged with ai_core as the agent's answer."""
    offer_id = _described(engine)
    backend = FakeBackend([_result(CARD | {"ai_core": ai_core})])
    triage_offer(AgentRunner(backend), engine, offer_id, profile)
    return offer_id


def _stands(engine: Engine, offer_id: int) -> tuple[str, str | None]:
    """The offer's state and the rule that set it aside."""
    with Session(engine) as session:
        offer = session.get_one(Offer, offer_id)
        return offer.state, offer.screened_rule


def _changes(engine: Engine) -> list[tuple[str | None, str, str]]:
    with Session(engine) as session:
        changes = session.scalars(select(StateChange).order_by(StateChange.id))
        return [(change.from_state, change.to_state, change.actor) for change in changes]


def _outcomes(engine: Engine) -> list[str]:
    """How each agent run ended, as the owner sees it in the trace."""
    with Session(engine) as session:
        return list(session.scalars(select(AgentRun.outcome).order_by(AgentRun.id)))


def _card_versions(engine: Engine) -> list[int]:
    with Session(engine) as session:
        return list(session.scalars(select(Triage.card_version)))


def test_the_card_and_the_prompt_define_whether_ai_is_the_core_of_the_job(profile: Profile):
    prompt = " ".join(triage_spec(TITLE, COMPANY, DESCRIPTION, profile).system_prompt.split())

    assert CARD_SCHEMA["properties"]["ai_core"] == {"enum": [True, False, None]}
    assert "ai_core" in CARD_SCHEMA["required"]
    # Tried on real offers outside this repository: its wording is kept whole.
    assert (
        "- ai_core: true when AI is what the person hired mainly builds: agents, LLM or RAG"
        " applications, AI automations or assistants, the AI features of a product; the full-stack"
        " or integration work around them changes nothing. false when the core of the job is"
        " something else (web, mobile or back-end applications, data pipelines, training machine"
        " learning models, infrastructure, administration of a tool, studies) and AI is absent,"
        " one mission or one past project among others, the company's sector, or only the tool"
        " used to code (Claude Code, Copilot, Cursor). null when the description does not say what"
        " the person builds. - "
    ) in prompt


@pytest.mark.parametrize(
    ("ai_core", "state", "rule", "actor"),
    [
        (False, "screened_out", "ai_core", "watch"),
        (True, "triaged", None, "triage"),
        (None, "triaged", None, "triage"),
    ],
)
def test_a_job_whose_core_is_not_ai_is_screened_out_for_an_ai_core_only_profile(
    engine: Engine,
    ai_core_only: Profile,
    ai_core: bool | None,
    state: str,
    rule: str | None,
    actor: str,
):
    offer_id = _triaged(engine, ai_core_only, ai_core)

    assert _stands(engine, offer_id) == (state, rule)
    assert _changes(engine) == [("described", state, actor)]
    assert _card_versions(engine) == [CARD_VERSION]  # kept: the candidate reads it on a rescue


def test_a_job_whose_core_is_not_ai_passes_for_a_profile_without_ai_core_only(
    engine: Engine, profile: Profile
):
    assert profile.triage.ai_core_only is False

    offer_id = _triaged(engine, profile, False)

    assert _stands(engine, offer_id) == ("triaged", None)


def test_an_offer_set_aside_by_ai_core_shows_with_its_rule_and_can_be_taken_back(
    engine: Engine, ai_core_only: Profile, client: TestClient
):
    offer_id = _triaged(engine, ai_core_only, False)

    [card] = client.get("/api/review", params={"view": "screened_out"}).json()
    assert (card["id"], card["rule"], card["score"]) == (offer_id, "ai_core", CARD["score"])
    labels = [
        json.loads((LOCALES / f"{language}.json").read_text(encoding="utf-8"))[
            "screened.rule.ai_core"
        ]
        for language in ("fr", "en")
    ]
    assert [label.replace("\N{RIGHT SINGLE QUOTATION MARK}", "'") for label in labels] == [
        "l'IA n'est pas au cœur du poste",
        "AI is not the core of the job",
    ]

    assert decide_offer(client, offer_id, "interested").status_code == 201
    assert _stands(engine, offer_id)[0] == "accepted"
    assert client.get("/api/review", params={"view": "screened_out"}).json() == []


@pytest.mark.parametrize(
    ("state", "after"),
    [
        ("triaged", ("screened_out", "ai_core")),
        ("later", ("later", None)),  # the candidate put it there: it stays
    ],
)
def test_an_offer_on_the_card_before_ai_core_gets_it_and_a_run_without_it_changes_nothing(
    engine: Engine,
    ai_core_only: Profile,
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    state: str,
    after: tuple[str, str | None],
):
    monkeypatch.setenv("APPLAI_DATA_DIR", str(tmp_path))
    offer_id = _triaged(engine, ai_core_only, None)
    if state == "later":
        assert decide_offer(client, offer_id, "later").status_code == 201
    with Session(engine) as session, session.begin():  # triaged between #866 and #1405
        session.execute(update(Triage).values(card_version=4))
    answers = [_result(WITHOUT_AI_CORE), _result(CARD | {"ai_core": False})]
    runner = AgentRunner(FakeBackend(answers))

    main(["retriage", "--new-card"], runner=runner)

    assert (_stands(engine, offer_id), _card_versions(engine)) == ((state, None), [4])
    assert "0 triaged again, 0 skipped, 1 failed." in capsys.readouterr().out

    main(["retriage", "--new-card"], runner=runner)

    assert (_stands(engine, offer_id), _card_versions(engine)) == (after, [5])
    assert "1 triaged again, 0 skipped, 0 failed." in capsys.readouterr().out


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(AgentError("triage", FailureKind.API_ERROR), id="failed run"),
        pytest.param(_result(WITHOUT_AI_CORE), id="card without ai_core"),
    ],
)
def test_a_failed_triage_sets_nothing_aside_and_a_retry_screens_the_offer(
    engine: Engine, ai_core_only: Profile, failure: AgentResult | AgentError
):
    offer_id = _described(engine)
    runner = AgentRunner(FakeBackend([failure, _result(CARD | {"ai_core": False})]))

    with pytest.raises(AgentError) as raised:
        triage_offer(runner, engine, offer_id, ai_core_only)

    assert (_stands(engine, offer_id), _card_versions(engine)) == (("described", None), [])
    assert _outcomes(engine) == [raised.value.kind]

    triage_offer(runner, engine, offer_id, ai_core_only)

    assert _stands(engine, offer_id) == ("screened_out", "ai_core")
    assert _changes(engine) == [("described", "screened_out", "watch")]
