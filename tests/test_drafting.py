"""Drafting: Opus writes answers and a cover letter, each sentence citing validated facts."""

import json
import threading
from collections.abc import Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import AgentRun, Application, DraftAnswer, Offer, StateChange
from applai.profile import Diffusion, Fact, FactStatus, Profile, load_profile
from applai.texts.correct import judge_warnings
from applai.texts.drafting import (
    DRAFTING_MODEL,
    DraftingError,
    draft_application,
    drafted_fields,
    redraft_answer,
)
from applai.texts.drafting_judge import JUDGE_MODEL
from applai.watch.scan import Watch

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
LEVER = "https://jobs.lever.co/pivoine-analytics/4f2a-data-engineer/apply"


def _field(label: str, kind: str) -> dict[str, Any]:
    return {"label": label, "type": kind, "required": False, "options": []}


IDENTITY = [_field("Nom complet", "text"), _field("E-mail", "email"),
            _field("Profil LinkedIn", "text"), _field("CV", "file")]  # fmt: skip
QUESTION = _field("Pourquoi Pivoine Analytics ?", "textarea")
EXTRA_DOCUMENTS = _field("Autres documents", "file")
LETTER_FIELD = _field("Lettre de motivation", "textarea")
SENTENCE = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
# Facts the agent must never see nor cite, beside the demo's F4 (to_confirm), F5 (forbidden).
HIDDEN = (
    Fact(id="F6", text="Cherche un poste chez Ortie Conseil.", status=FactStatus.VALIDATED,
         diffusion=Diffusion.NEVER),
    Fact(id="F7", text="A échoué au concours de 2019.", status=FactStatus.FORBIDDEN,
         diffusion=Diffusion.ANYWHERE),
)  # fmt: skip


def _sentences(*facts: str) -> list[dict[str, Any]]:
    return [{"text": f"{SENTENCE} (#F3)", "facts": list(facts)}]


def _result(output: dict[str, Any]) -> AgentResult:
    usage = Usage(model=DRAFTING_MODEL, duration_ms=9000, input_tokens=4000, output_tokens=600)
    return AgentResult(output=output, usage=usage)


ANSWER = _result({"answers": {"4": _sentences("F3")}})
SUPPORTED = _result({"verdicts": [{"supported": True, "reason": None}]})


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_profile_without_cv_sources(tmp_path)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    engine = open_database(data_dir)
    yield engine
    engine.dispose()


@pytest.fixture
def profile() -> Profile:
    demo = load_profile(DEMO_DIR)
    return demo.model_copy(update={"facts": (*demo.facts, *HIDDEN)})


def _application(
    engine: Engine, fields: list[dict[str, Any]] | None, state: str = "form_captured", **more: Any
) -> int:
    """An application of the fictional Pivoine Analytics, put in state directly; its id."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer", company="Pivoine Analytics",
                      description="Pivoine Analytics suit les prêts des bibliothèques.",
                      state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state, form_url=LEVER,
                                  form_fields=fields, **more)  # fmt: skip
        session.add(application)
        session.flush()
        return application.id


def _get(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def _answers(engine: Engine) -> list[DraftAnswer]:
    with Session(engine) as session:
        return list(session.scalars(select(DraftAnswer).order_by(DraftAnswer.id)))


def test_an_open_question_gets_a_stored_answer_and_the_application_is_drafted(
    engine: Engine, profile: Profile
):
    application_id = _application(engine, [*IDENTITY, QUESTION])

    draft_application(AgentRunner(FakeBackend([ANSWER])), engine, application_id, profile)

    [answer] = _answers(engine)
    with Session(engine) as session:
        run = session.scalars(select(AgentRun).where(AgentRun.agent == "drafting")).one()
        change = session.scalars(select(StateChange)).one()
    assert (answer.application_id, answer.agent_run_id) == (application_id, run.id)
    assert (answer.kind, answer.field_index, answer.label) == ("question", 4, QUESTION["label"])
    assert (answer.sentences, answer.text, answer.status) == (_sentences("F3"), SENTENCE, "pending")
    assert (run.agent, run.model, run.effort, run.application_id, run.outcome) == (
        "drafting", DRAFTING_MODEL, "high", application_id, "ok",
    )  # fmt: skip
    assert (change.from_state, change.to_state, change.actor) == (
        "form_captured", "drafted", "drafting",
    )  # fmt: skip
    assert _get(engine, application_id).draft_error is None


def test_only_validated_facts_whose_diffusion_is_not_never_reach_the_prompt(
    engine: Engine, profile: Profile
):
    application_id = _application(engine, [*IDENTITY, QUESTION])
    backend = FakeBackend([ANSWER, SUPPORTED])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    spec = backend.specs[0]
    sent = spec.system_prompt + spec.input
    shown = {fact.id for fact in profile.facts if fact.text in sent}
    assert shown == {"F1", "F2", "F3"}
    assert all(f'"{fact}"' not in sent for fact in ("F4", "F5", "F6", "F7"))


TWO_SENTENCES: list[dict[str, Any]] = [
    {"text": SENTENCE, "facts": ["F3"]},
    {"text": "J'ai réduit le pipeline de nuit de 6 heures à 4 minutes.", "facts": ["F2"]},
]
REASON = "F2 says 40 minutes, not 4."
FLAGGED = {"supported": False, "reason": REASON}


def test_the_judge_checks_each_sentence_against_its_cited_facts_and_its_flags_are_kept(
    engine: Engine, profile: Profile
):
    application_id = _application(engine, [*IDENTITY, QUESTION])
    judged = _result({"verdicts": [{"supported": True, "reason": None}, FLAGGED]})
    backend = FakeBackend([_result({"answers": {"4": TWO_SENTENCES}}), judged])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    [answer] = _answers(engine)
    assert answer.judge_issues == [{"sentence": 1, "reason": REASON}]
    assert _get(engine, application_id).state == "drafted"
    with Session(engine) as session:
        runs = session.scalars(select(AgentRun).order_by(AgentRun.id)).all()
        assert [(r.agent, r.application_id, r.outcome) for r in runs] == [
            ("drafting", application_id, "ok"), ("drafting_judge", application_id, "ok"),
        ]  # fmt: skip
    # Each sentence reaches the judge with the text of the facts it cites, and no other fact.
    judge = backend.specs[1]
    assert (judge.name, judge.model, judge.effort) == ("drafting_judge", JUDGE_MODEL, "medium")
    facts = {fact.id: fact.text for fact in profile.facts}
    assert all(sentence["text"] in judge.input for sentence in TWO_SENTENCES)
    assert facts["F2"] in judge.input and facts["F3"] in judge.input
    assert all(facts[f] not in judge.input for f in ("F1", "F4", "F5", "F6", "F7"))


def test_the_judge_is_told_to_write_its_reasons_in_french(engine: Engine, profile: Profile):
    application_id = _application(engine, [*IDENTITY, QUESTION])
    supported = _result({"verdicts": [{"supported": True, "reason": None}] * 2})
    backend = FakeBackend([_result({"answers": {"4": TWO_SENTENCES}}), supported])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    assert "Write reason in French" in " ".join(backend.specs[1].system_prompt.split())


@pytest.mark.parametrize(
    ("judged", "issues"),
    [(SUPPORTED, []), (_result({"verdicts": [FLAGGED]}), [{"sentence": 0, "reason": REASON}]),
     (_result({"verdicts": []}), None)],
    ids=["all-supported", "flagged", "judge-failed"],
)  # fmt: skip
def test_the_judge_never_blocks_the_application(
    engine: Engine, profile: Profile, judged: AgentResult, issues: list[Any] | None
):
    application_id = _application(engine, [*IDENTITY, QUESTION])

    draft_application(AgentRunner(FakeBackend([ANSWER, judged])), engine, application_id, profile)

    [answer] = _answers(engine)
    application = _get(engine, application_id)
    assert (answer.judge_issues, application.state, application.draft_error) == (
        issues, "drafted", None,
    )  # fmt: skip


@pytest.mark.parametrize(
    "facts",
    [["F4"], ["F5"], ["F6"], ["F7"], ["F99"], ["F3", "F4"], []],
    ids=["to_confirm", "forbidden-never", "validated-never", "forbidden", "unknown",
         "one-of-two", "no-fact"],
)  # fmt: skip
def test_an_answer_citing_a_fact_it_may_not_use_is_refused_and_nothing_is_stored(
    engine: Engine, profile: Profile, facts: list[str]
):
    application_id = _application(engine, [*IDENTITY, QUESTION])
    runner = AgentRunner(FakeBackend([_result({"answers": {"4": _sentences(*facts)}})]))

    with pytest.raises((DraftingError, AgentError)):
        draft_application(runner, engine, application_id, profile)

    application = _get(engine, application_id)
    assert (application.state, _answers(engine)) == ("form_captured", [])
    assert application.draft_error
    with Session(engine) as session:
        assert session.scalars(select(AgentRun.outcome)).one() != "ok"


# Long enough for the letter's body to have 200 to 250 words (applai.texts.drafting.LETTER_WORDS).
PIPELINE = "J'ai réduit le pipeline de nuit à 40 minutes" + " en continu" * 90
PARAGRAPHS = [  # the body of a letter in 3 paragraphs, each sentence citing a validated fact
    [{"text": "Le suivi des prêts de Pivoine Analytics m'intéresse.", "facts": ["F1"]}],
    [{"text": SENTENCE, "facts": ["F3"]}, {"text": f"{PIPELINE} (#F2).", "facts": ["F2"]}],
    [{"text": "Je serais heureuse d'en parler avec vous.", "facts": ["F1"]}],
]  # fmt: skip
BODY = (
    "Le suivi des prêts de Pivoine Analytics m'intéresse.\n\n"
    f"{SENTENCE} {PIPELINE}.\n\n"
    "Je serais heureuse d'en parler avec vous."
)
LETTER = _result({"answers": {}, "formal": False, "cover_letter": PARAGRAPHS})
LETTER_JUDGED = _result({"verdicts": [{"supported": True, "reason": None}] * 4})
SUPPORTED_3 = _result({"verdicts": [{"supported": True, "reason": None}] * 3})
ENGLISH = "You will model our delivery data and build forecasts for the teams of the warehouses."


def _words(count: int, paragraphs: int = 3) -> list[list[dict[str, Any]]]:
    """A letter body of count words in paragraphs paragraphs, each sentence citing F1."""
    sizes = [count // paragraphs] * (paragraphs - 1)
    sizes.append(count - sum(sizes))
    return [[{"text": " ".join(["mot"] * size) + ".", "facts": ["F1"]}] for size in sizes]


@pytest.mark.parametrize(
    ("body", "problem"),
    [(_words(220, 2), "2 paragraphs, not 3"), (_words(220, 4), "4 paragraphs, not 3"),
     (_words(179), "179 words, not 180 to 275"), (_words(276), "276 words, not 180 to 275")],
    ids=["2-paragraphs", "4-paragraphs", "179-words", "276-words"],
)  # fmt: skip
def test_a_letter_not_in_3_paragraphs_of_200_to_250_words_give_or_take_10_percent_is_refused(
    engine: Engine, profile: Profile, body: list[list[dict[str, Any]]], problem: str
):
    application_id = _application(engine, [LETTER_FIELD])
    runner = AgentRunner(FakeBackend([
        _result({"answers": {}, "formal": False, "cover_letter": body}),
        _result({"answers": {}, "formal": False, "cover_letter": _words(256)}), SUPPORTED_3,
    ]))  # fmt: skip

    with pytest.raises(DraftingError, match=problem):
        draft_application(runner, engine, application_id, profile)

    application = _get(engine, application_id)
    assert (application.state, application.draft_error, _answers(engine)) == (
        "form_captured", f"Drafting refused: the cover letter has {problem}.", [],
    )  # fmt: skip
    with Session(engine) as session:
        assert session.scalars(select(AgentRun.outcome)).one() == "letter_structure"
    # A retry drafts it once, with a letter of 256 words: over 250, within the 10 % margin.
    draft_application(runner, engine, application_id, profile)
    assert _get(engine, application_id).state == "drafted"
    assert [a.application_id for a in _answers(engine)] == [application_id]


BASE_LETTER = "Madame, Monsieur,\n\nLe suivi des prêts me passionne depuis longtemps.\n"


def _base_letter_input(directory: Path, engine: Engine, letter: str | None) -> dict[str, Any]:
    """The input of a letter's Drafting run with directory's profile, its base letter
    written in French first when given."""
    directory.mkdir()
    write_profile_without_cv_sources(directory)
    if letter is not None:
        (directory / "letter").mkdir()
        (directory / "letter" / "cover_letter_fr.md").write_text(letter, encoding="utf-8")
    backend = FakeBackend(
        [_result({"answers": {}, "formal": False, "cover_letter": _words(220)}), SUPPORTED_3]
    )
    draft_application(AgentRunner(backend), engine, _application(engine, [LETTER_FIELD]),
                      load_profile(directory))  # fmt: skip
    return json.loads(backend.specs[0].input)


def test_the_base_letter_of_the_letters_language_is_sent_as_base_letter_and_none_without_it(
    engine: Engine, tmp_path: Path
):
    sent = _base_letter_input(tmp_path / "with", engine, BASE_LETTER)
    unchanged = _base_letter_input(tmp_path / "without", engine, None)

    assert sent.pop("base_letter") == BASE_LETTER.strip()
    assert sent == unchanged and "base_letter" not in unchanged
    # Only the letter's language: an English one is not sent with a French letter.
    english = tmp_path / "english"
    english.mkdir()
    (english / "letter").mkdir()
    (english / "letter" / "cover_letter_en.md").write_text(BASE_LETTER, encoding="utf-8")
    write_profile_without_cv_sources(english)
    assert load_profile(english).base_letters.en == BASE_LETTER.strip()
    backend = FakeBackend(
        [_result({"answers": {}, "formal": False, "cover_letter": _words(220)}), SUPPORTED_3]
    )
    draft_application(AgentRunner(backend), engine, _application(engine, [LETTER_FIELD]),
                      load_profile(english))  # fmt: skip
    assert "base_letter" not in json.loads(backend.specs[0].input)


@pytest.mark.parametrize("facts", [["F4"], ["F5"], ["F99"]], ids=["to_confirm", "forbidden",
                                                                  "unknown"])  # fmt: skip
def test_a_sentence_taken_from_the_base_letter_with_no_valid_fact_is_refused(
    engine: Engine, tmp_path: Path, facts: list[str]
):
    write_profile_without_cv_sources(tmp_path)
    (tmp_path / "letter").mkdir()
    (tmp_path / "letter" / "cover_letter_fr.md").write_text(BASE_LETTER, encoding="utf-8")
    body = _words(220)
    body[0].insert(0, {"text": "Le suivi des prêts me passionne depuis longtemps.",
                       "facts": facts})  # fmt: skip
    application_id = _application(engine, [LETTER_FIELD])
    backend = FakeBackend([_result({"answers": {}, "formal": False, "cover_letter": body})])

    with pytest.raises(DraftingError, match="Drafting refused: a sentence cites"):
        draft_application(AgentRunner(backend), engine, application_id, load_profile(tmp_path))

    assert "base_letter" in json.loads(backend.specs[0].input)
    application = _get(engine, application_id)
    assert (application.state, _answers(engine)) == ("form_captured", [])
    assert application.draft_error and application.draft_error.startswith("Drafting refused:")
    with Session(engine) as session:
        assert session.scalars(select(AgentRun.outcome)).one() == "invalid_citation"


@pytest.mark.parametrize(
    ("description", "greeting", "sign_off"),
    [(None, "Madame, Monsieur,", "Cordialement,"), (ENGLISH, "Dear Hiring Team,", "Kind regards,")],
    ids=["french", "english"],
)  # fmt: skip
def test_a_letter_is_stored_in_paragraphs_between_a_greeting_and_a_sign_off_in_the_offer_language(
    engine: Engine, profile: Profile, description: str | None, greeting: str, sign_off: str
):
    application_id = _application(engine, [*IDENTITY, LETTER_FIELD])
    if description:
        with Session(engine) as session, session.begin():
            offer_id = session.get_one(Application, application_id).offer_id
            session.get_one(Offer, offer_id).description = description
    backend = FakeBackend([LETTER, LETTER_JUDGED])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    [answer] = _answers(engine)
    assert answer.text == f"{greeting}\n\n{BODY}\n\n{sign_off}\nJeanne Dupont"
    # Every sentence of every paragraph is kept with its citations, and judged.
    assert [s["facts"] for s in answer.sentences] == [["F1"], ["F3"], ["F2"], ["F1"]]
    assert answer.judge_issues == []
    assert _get(engine, application_id).state == "drafted"


def test_a_letter_of_250_words_the_most_allowed_is_stored(engine: Engine, profile: Profile):
    application_id = _application(engine, [LETTER_FIELD])
    drafted = _result({"answers": {}, "formal": False, "cover_letter": _words(250)})
    runner = AgentRunner(FakeBackend([drafted, SUPPORTED_3]))

    draft_application(runner, engine, application_id, profile)

    assert _get(engine, application_id).state == "drafted"


def test_a_rejected_letter_is_drafted_again_in_paragraphs_and_refused_over_275_words(
    engine: Engine, profile: Profile
):
    application_id = _application(engine, [LETTER_FIELD])
    draft_application(AgentRunner(FakeBackend([LETTER, LETTER_JUDGED])), engine, application_id,
                      profile)  # fmt: skip
    [letter] = _answers(engine)
    with Session(engine) as session, session.begin():
        session.get_one(DraftAnswer, letter.id).status = "rejected"
    runner = AgentRunner(FakeBackend([
        _result({"answers": {}, "formal": False, "cover_letter": _words(276)}),
        _result({"answers": {}, "formal": False, "cover_letter": PARAGRAPHS[::-1]}), LETTER_JUDGED,
    ]))  # fmt: skip

    with pytest.raises(DraftingError, match="276 words"):
        redraft_answer(runner, engine, letter.id, "Plus court.", profile)
    redraft_answer(runner, engine, letter.id, "Commence par la prévision.", profile)

    [answer] = _answers(engine)
    body = "\n\n".join(BODY.split("\n\n")[::-1])
    assert answer.text == f"Madame, Monsieur,\n\n{body}\n\nCordialement,\nJeanne Dupont"
    assert answer.status == "pending"
    with Session(engine) as session:
        outcomes = session.scalars(select(AgentRun.outcome).where(AgentRun.agent == "drafting"))
        assert list(outcomes) == ["ok", "letter_structure", "ok"]


# A question in its label: with no letter asked, a message without one takes the letter.
MESSAGE_FIELD = _field("Message : pourquoi nous ?", "textarea")
JOB = _field("Votre métier", "text")


def test_a_short_field_and_a_message_are_sent_marked_as_such(engine: Engine, profile: Profile):
    application_id = _application(engine, [JOB, MESSAGE_FIELD, QUESTION])
    output = {"answers": {"0": [{"text": "Data engineer", "facts": ["F1"]}],
                          "1": _sentences("F3"), "2": _sentences("F3")}}  # fmt: skip
    backend = FakeBackend([_result(output), SUPPORTED_3])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    assert json.loads(backend.specs[0].input)["questions"] == [
        {"field": 0, "label": "Votre métier", "type": "text"},
        {"field": 1, "label": MESSAGE_FIELD["label"], "message": True},
        {"field": 2, "label": QUESTION["label"]},  # as before: the demo's recordings still replay
    ]
    prompt = backend.specs[0].system_prompt
    assert "at most 5 words" in prompt and "name the company" in prompt
    assert [a.text for a in _answers(engine)][::2] == ["Data engineer", SENTENCE]


@pytest.mark.parametrize(
    ("description", "greeting", "closing"),
    [(None, "Bonjour,", "Cordialement,"), (ENGLISH, "Hello,", "Kind regards,")],
    ids=["french", "english"],
)  # fmt: skip
def test_a_message_is_stored_between_a_greeting_and_a_closing_line_in_the_offer_language(
    engine: Engine, profile: Profile, description: str | None, greeting: str, closing: str
):
    application_id = _application(engine, [*IDENTITY, MESSAGE_FIELD])
    if description:
        with Session(engine) as session, session.begin():
            offer_id = session.get_one(Application, application_id).offer_id
            session.get_one(Offer, offer_id).description = description
    runner = AgentRunner(FakeBackend([_result({"answers": {"4": _sentences("F3")}}), SUPPORTED]))

    draft_application(runner, engine, application_id, profile)

    [answer] = _answers(engine)
    assert answer.text == f"{greeting}\n\n{SENTENCE}\n\n{closing}\nJeanne Dupont"
    assert (answer.kind, answer.sentences) == ("question", _sentences("F3"))
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.get_one(DraftAnswer, answer.id).status = "rejected"
    again = [{"text": "J'ai réduit le pipeline de nuit à 40 minutes.", "facts": ["F2"]}]
    runner = AgentRunner(FakeBackend([_result({"answers": {"4": again}}), SUPPORTED]))

    redraft_answer(runner, engine, answer.id, "Parle du pipeline.", profile)

    [answer] = _answers(engine)
    assert answer.text == (
        f"{greeting}\n\nJ'ai réduit le pipeline de nuit à 40 minutes.\n\n{closing}\nJeanne Dupont"
    )


TO_RECRUITER = _field("Message au recruteur", "textarea")
LUMEN = [{"text": "Le suivi des ventes de Brasserie Lumen m'intéresse.", "facts": ["F1"]}]


def _lumen(
    engine: Engine, profile: Profile, fields: list[dict[str, Any]], output: dict[str, Any]
) -> FakeBackend:
    """The Drafting backend of a Brasserie Lumen application of these fields, once drafted."""
    application_id = _application(engine, fields)
    _company(engine, application_id, "Brasserie Lumen")
    drafted = [*output["answers"].values(), *output.get("cover_letter", [])]
    verdicts = [{"supported": True, "reason": None}] * sum(len(s) for s in drafted)
    backend = FakeBackend([_result(output), _result({"verdicts": verdicts})])
    draft_application(AgentRunner(backend), engine, application_id, profile)
    assert _get(engine, application_id).state == "drafted"
    return backend


def test_a_message_field_with_no_letter_asked_elsewhere_gets_the_cover_letter(
    engine: Engine, profile: Profile
):
    output: dict[str, Any] = {
        "answers": {},
        "formal": False,
        "cover_letter": [LUMEN, *PARAGRAPHS[1:]],
    }
    backend = _lumen(engine, profile, [*IDENTITY, TO_RECRUITER], output)

    sent = json.loads(backend.specs[0].input)
    assert sent["questions"] == []
    assert sent["cover_letter"] == {"field": 4, "label": TO_RECRUITER["label"]}
    [answer] = _answers(engine)
    assert (answer.kind, answer.field_index, answer.judge_issues) == ("cover_letter", 4, [])
    letter = "\n\n".join(["Le suivi des ventes de Brasserie Lumen m'intéresse.",
                          *BODY.split("\n\n")[1:]])  # fmt: skip
    assert answer.text == f"Madame, Monsieur,\n\n{letter}\n\nCordialement,\nJeanne Dupont"
    # The message takes it before a slot for other documents (the issue's decision 2).
    assert drafted_fields([*IDENTITY, EXTRA_DOCUMENTS, TO_RECRUITER]) == ([], 5)


def test_a_message_beside_a_letter_file_stays_a_short_note(engine: Engine, profile: Profile):
    fields = [*IDENTITY, TO_RECRUITER, _field("Lettre de motivation", "file")]
    output = {"answers": {"4": LUMEN}, "formal": False, "cover_letter": [LUMEN, *PARAGRAPHS[1:]]}
    backend = _lumen(engine, profile, fields, output)

    sent = json.loads(backend.specs[0].input)
    assert sent["questions"] == [{"field": 4, "label": TO_RECRUITER["label"], "message": True}]
    assert sent["cover_letter"] == {"field": 5, "label": "Lettre de motivation"}
    assert [(a.kind, a.field_index) for a in _answers(engine)] == [("question", 4),
                                                                   ("cover_letter", 5)]  # fmt: skip


def test_a_message_whose_label_asks_a_question_stays_a_short_note(engine: Engine, profile: Profile):
    why = _field("Message : pourquoi Brasserie Lumen ?", "textarea")
    backend = _lumen(engine, profile, [*IDENTITY, why], {"answers": {"4": LUMEN}})

    sent = json.loads(backend.specs[0].input)
    assert sent["questions"] == [{"field": 4, "label": why["label"], "message": True}]
    assert "cover_letter" not in sent
    [answer] = _answers(engine)
    assert answer.kind == "question"
    assert answer.text == f"Bonjour,\n\n{LUMEN[0]['text']}\n\nCordialement,\nJeanne Dupont"


# The judge's checks by code on the whole answer (#563): stored with sentence null.
NORTHWIND = "J'ai été data engineer trois ans chez Northwind."
SHORT_VALUE = {"sentence": None, "reason": "short_value"}
NOT_NAMED = {"sentence": None, "reason": "company_not_named"}


def _company(engine: Engine, application_id: int, company: str) -> None:
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, application_id).offer_id
        session.get_one(Offer, offer_id).company = company


def test_a_short_field_answered_with_a_sentence_gets_the_judge_warning_short_value(
    engine: Engine, profile: Profile
):
    current = _field("Poste actuel", "text")
    application_id = _application(engine, [JOB, current, QUESTION])
    output = {"answers": {"0": [{"text": NORTHWIND, "facts": ["F1"]}],
                          "1": [{"text": "Data engineer", "facts": ["F1"]}],
                          "2": [{"text": NORTHWIND, "facts": ["F1"]}]}}  # fmt: skip
    draft_application(AgentRunner(FakeBackend([_result(output), SUPPORTED_3])), engine,
                      application_id, profile)  # fmt: skip

    sentence, value, question = _answers(engine)
    assert [judge_warnings(a.judge_issues) for a in (sentence, value, question)] == [
        ["judge_answer:short_value"], [], [],  # a textarea's answer is not a short field
    ]  # fmt: skip
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.get_one(DraftAnswer, value.id).status = "rejected"
    again = _result({"answers": {"1": [{"text": f"{NORTHWIND[:-1]} !", "facts": ["F1"]}]}})

    redraft_answer(AgentRunner(FakeBackend([again, SUPPORTED])), engine, value.id, "Plus précis.",
                   profile)  # fmt: skip

    assert _answers(engine)[1].judge_issues == [SHORT_VALUE]


NAMED = [{"text": "Le suivi des prêts chez BRÎGHTLAKE m'intéresse.", "facts": ["F1"]}]


@pytest.mark.parametrize(
    ("field", "body", "issues"),
    [(LETTER_FIELD, PARAGRAPHS, [NOT_NAMED]), (LETTER_FIELD, [NAMED, *PARAGRAPHS[1:]], []),
     (MESSAGE_FIELD, [_sentences("F3")], [NOT_NAMED]), (MESSAGE_FIELD, [NAMED], [])],
    ids=["letter", "letter-naming-it", "message", "message-naming-it"],
)  # fmt: skip
def test_a_letter_or_a_message_that_never_names_the_company_gets_company_not_named(
    engine: Engine,
    profile: Profile,
    field: dict[str, Any],
    body: list[list[dict[str, Any]]],
    issues: list[dict[str, Any]],
):
    application_id = _application(engine, [*IDENTITY, field])
    _company(engine, application_id, "Brightlake")
    letter = field is LETTER_FIELD
    output: dict[str, Any] = (
        {"answers": {}, "formal": False, "cover_letter": body}
        if letter
        else {"answers": {"4": body[0]}}
    )
    verdicts = [{"supported": True, "reason": None}] * sum(len(p) for p in body)
    backend = FakeBackend([_result(output), _result({"verdicts": verdicts})])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    [answer] = _answers(engine)
    assert answer.judge_issues == issues
    assert judge_warnings(answer.judge_issues) == [f"judge_answer:{i['reason']}" for i in issues]
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.get_one(DraftAnswer, answer.id).status = "rejected"
    backend = FakeBackend([_result(output), _result({"verdicts": verdicts})])

    redraft_answer(AgentRunner(backend), engine, answer.id, "Encore.", profile)

    assert _answers(engine)[0].judge_issues == issues


@pytest.mark.parametrize(
    ("company", "issues"),
    [
        ("SA", [NOT_NAMED]),
        ("", [NOT_NAMED]),
        ("Brightlake SA", []),
        ("Brightlake Groupe", []),
        ("Groupe Brightlake", [NOT_NAMED]),
    ],
    ids=["legal-form-alone", "empty", "sa-dropped", "groupe-dropped", "leading-groupe-kept"],
)
def test_a_company_whose_whole_name_is_a_legal_form_or_empty_is_never_named_by_any_letter(
    engine: Engine, profile: Profile, company: str, issues: list[dict[str, Any]]
):
    application_id = _application(engine, [*IDENTITY, LETTER_FIELD])
    _company(engine, application_id, company)
    body = [NAMED, *PARAGRAPHS[1:]]  # names BRÎGHTLAKE only
    backend = FakeBackend(
        [_result({"answers": {}, "formal": False, "cover_letter": body}), LETTER_JUDGED]
    )

    draft_application(AgentRunner(backend), engine, application_id, profile)

    assert _answers(engine)[0].judge_issues == issues


def test_the_code_checks_are_stored_with_the_verdicts_and_a_failed_judge_leaves_none(
    engine: Engine, profile: Profile
):
    flagged, failed = _application(engine, [JOB]), _application(engine, [JOB])
    output = _result({"answers": {"0": [{"text": NORTHWIND, "facts": ["F1"]}]}})
    runner = AgentRunner(FakeBackend([output, _result({"verdicts": [FLAGGED]}),
                                      output, _result({"verdicts": []})]))  # fmt: skip

    draft_application(runner, engine, flagged, profile)
    draft_application(runner, engine, failed, profile)

    first, second = _answers(engine)
    assert first.judge_issues == [{"sentence": 0, "reason": REASON}, SHORT_VALUE]
    assert (second.judge_issues, judge_warnings(second.judge_issues)) == (None, ["not_judged"])
    assert [_get(engine, a).state for a in (flagged, failed)] == ["drafted", "drafted"]


@pytest.mark.parametrize("slot", [EXTRA_DOCUMENTS, LETTER_FIELD], ids=["other-docs", "asked"])
def test_a_form_with_a_slot_for_a_letter_gets_a_cover_letter(
    engine: Engine, profile: Profile, slot: dict[str, Any]
):
    application_id = _application(engine, [*IDENTITY, slot])
    backend = FakeBackend([LETTER])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    [answer] = _answers(engine)
    assert (answer.kind, answer.field_index, answer.label) == ("cover_letter", 4, slot["label"])
    assert '"cover_letter"' in backend.specs[0].input
    assert _get(engine, application_id).state == "drafted"


@pytest.mark.parametrize("label", ["Autre document", "Pièce jointe"])
def test_a_second_file_field_with_a_generic_label_still_takes_the_cover_letter(
    engine: Engine, profile: Profile, label: str
):
    fields = [_field("CV", "file"), _field(label, "file")]
    application_id = _application(engine, fields)

    draft_application(AgentRunner(FakeBackend([LETTER])), engine, application_id, profile)

    assert drafted_fields(fields) == ([], 1)
    [answer] = _answers(engine)
    assert (answer.kind, answer.field_index, answer.label) == ("cover_letter", 1, label)


def test_a_letter_asked_as_a_textarea_and_as_a_file_is_drafted_for_the_file(
    engine: Engine, profile: Profile
):
    fields = [*IDENTITY, LETTER_FIELD, _field("Lettre de motivation", "file")]
    application_id = _application(engine, fields)

    draft_application(AgentRunner(FakeBackend([LETTER])), engine, application_id, profile)

    [answer] = _answers(engine)
    assert (answer.kind, answer.field_index) == ("cover_letter", 5)
    assert _get(engine, application_id).state == "drafted"


def test_a_letter_asked_only_as_a_textarea_in_english_fills_the_textarea(
    engine: Engine, profile: Profile
):
    application_id = _application(engine, [*IDENTITY, _field("Cover letter", "textarea")])

    draft_application(AgentRunner(FakeBackend([LETTER])), engine, application_id, profile)

    [answer] = _answers(engine)
    assert (answer.kind, answer.field_index) == ("cover_letter", 4)


def test_a_form_with_only_identity_and_a_cv_is_drafted_with_no_agent_run(
    engine: Engine, profile: Profile
):
    application_id = _application(engine, IDENTITY)
    backend = FakeBackend([])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    assert (backend.specs, _answers(engine)) == ([], [])
    assert _get(engine, application_id).state == "drafted"


@pytest.fixture
def client(data_dir: Path, engine: Engine) -> Iterator[TestClient]:
    runner = AgentRunner(FakeBackend([ANSWER, SUPPORTED]))
    watch = Watch(http=httpx2.Client(), runner=runner, ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def test_drafting_is_retried_on_a_failed_application_and_refused_in_other_states(
    engine: Engine, client: TestClient
):
    failed = _application(engine, [*IDENTITY, QUESTION], draft_error="agent drafting failed")
    created = _application(engine, None, state="created")
    drafted = _application(engine, IDENTITY, state="drafted")

    retried = client.post(f"/api/applications/{failed}/draft")

    assert retried.status_code == 202
    application = _get(engine, failed)
    assert (application.state, application.draft_error) == ("drafted", None)
    refused = [client.post(f"/api/applications/{i}/draft").status_code for i in (created, drafted)]
    assert refused == [409, 409]


@contextmanager
def _client_on(data_dir: Path, backend: FakeBackend) -> Generator[tuple[TestClient, AgentRunner]]:
    runner = AgentRunner(backend)
    watch = Watch(http=httpx2.Client(), runner=runner, ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client, runner


def test_a_draft_asked_while_one_runs_for_the_application_is_refused_with_409(
    data_dir: Path, engine: Engine
):
    application_id = _application(engine, [*IDENTITY, QUESTION], draft_error="agent failed")
    hold = threading.Event()
    backend = FakeBackend([ANSWER, SUPPORTED, ANSWER, SUPPORTED], hold=hold)
    url = f"/api/applications/{application_id}/draft"

    with _client_on(data_dir, backend) as (client, _), ThreadPoolExecutor() as pool:
        first = pool.submit(client.post, url)
        try:
            assert backend.started.wait(10)  # the first draft runs, held in the runner
            second = pool.submit(client.post, url).result(10)
            calls_while_held = [spec.name for spec in backend.specs]
        finally:
            hold.set()
        assert first.result(10).status_code == 202

    assert second.status_code == 409
    assert calls_while_held == ["drafting"]
    assert _get(engine, application_id).state == "drafted"


def test_after_a_draft_ends_failed_or_drafted_a_new_one_starts(data_dir: Path, engine: Engine):
    application_id = _application(engine, [*IDENTITY, QUESTION])
    refused = _result({"answers": {"4": _sentences("F5")}})  # F5 is forbidden
    backend = FakeBackend([refused, ANSWER, SUPPORTED])
    url = f"/api/applications/{application_id}/draft"

    with _client_on(data_dir, backend) as (client, runner):
        failed = client.post(url)
        error = _get(engine, application_id).draft_error
        retried = client.post(url)
        runner.lock("drafting", application_id=application_id).release()  # nothing holds it

    assert (failed.status_code, retried.status_code) == (202, 202)
    assert error is not None and error.startswith("Drafting refused")
    assert [spec.name for spec in backend.specs] == ["drafting", "drafting", "drafting_judge"]
    assert _get(engine, application_id).state == "drafted"


@pytest.mark.parametrize(
    "stale", [{"fill_error": "fill_not_filled"}, {"form_url_error": "form_page_not_read"}]
)
def test_a_draft_retry_forgets_a_fill_or_form_error_left_on_a_form_captured_row(
    data_dir: Path, engine: Engine, stale: dict[str, str]
):
    application_id = _application(engine, [*IDENTITY, QUESTION], **stale)
    failure = AgentError("drafting", FailureKind.TIMEOUT)
    backend = FakeBackend([failure, ANSWER, SUPPORTED])
    url = f"/api/applications/{application_id}/draft"

    with _client_on(data_dir, backend) as (client, _):
        failed = client.post(url)
        [failed_row] = client.get("/api/applications").json()["in_progress"]
        retried = client.post(url)
        [retried_row] = client.get("/api/applications").json()["waiting"]  # at its gate

    assert (failed.status_code, retried.status_code) == (202, 202)
    # the retry that fails again shows the new failure, and the state did not move
    assert (failed_row["state"], failed_row["cause"]["code"]) == ("form_captured", "step_failed")
    assert failed_row["draft_error"] == "agent drafting failed: timeout"
    assert [stale_error for stale_error in stale if failed_row[stale_error]] == []
    assert (retried_row["state"], retried_row["cause"]) == ("drafted", None)
    assert _get(engine, application_id).send_authorized_at is None  # nothing was sent


def test_a_draft_that_crashed_does_not_block_its_application(data_dir: Path, engine: Engine):
    application_id = _application(engine, [*IDENTITY, QUESTION])
    backend = FakeBackend([RuntimeError("the run crashed"), ANSWER, SUPPORTED])
    url = f"/api/applications/{application_id}/draft"

    with _client_on(data_dir, backend) as (client, _):
        crashed = client.post(url)
        error = _get(engine, application_id).draft_error
        retried = client.post(url)

    assert (crashed.status_code, retried.status_code) == (202, 202)
    assert error == "RuntimeError"
    assert _get(engine, application_id).state == "drafted"


def _long(field: str, words: int) -> AgentResult:
    """An answer to the field of words words, citing F3."""
    return _result({"answers": {field: [{"text": " ".join(["mot"] * words), "facts": ["F3"]}]}})


def test_the_prompt_asks_a_plain_open_answer_of_about_150_words_the_essential_first(
    engine: Engine, profile: Profile
):
    application_id = _application(engine, [*IDENTITY, QUESTION])
    backend = FakeBackend([ANSWER, SUPPORTED])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    prompt = " ".join(backend.specs[0].system_prompt.split())
    assert 'Any other question, not "text" nor a message: about 150 words, 200 at most' in prompt
    assert "its first sentences carry the essential" in prompt


def test_a_plain_answer_of_201_words_is_refused_nothing_is_stored_and_a_retry_drafts_200(
    engine: Engine, profile: Profile
):
    application_id = _application(engine, [*IDENTITY, QUESTION])
    runner = AgentRunner(FakeBackend([_long("4", 201), _long("4", 200), SUPPORTED]))

    with pytest.raises(DraftingError, match="201 words, more than 200"):
        draft_application(runner, engine, application_id, profile)

    application = _get(engine, application_id)
    assert (application.state, _answers(engine)) == ("form_captured", [])
    assert application.draft_error == "Drafting refused: the answer has 201 words, more than 200."
    draft_application(runner, engine, application_id, profile)
    [answer] = _answers(engine)
    assert (len(answer.text.split()), _get(engine, application_id).state) == (200, "drafted")
    with Session(engine) as session:
        query = select(AgentRun.outcome).where(AgentRun.agent == "drafting").order_by(AgentRun.id)
        assert list(session.scalars(query)) == ["answer_too_long", "ok"]


def test_a_rejected_answer_drafted_again_over_200_words_is_refused_and_keeps_its_version(
    engine: Engine, profile: Profile
):
    application_id = _application(engine, [*IDENTITY, QUESTION])
    draft_application(AgentRunner(FakeBackend([ANSWER, SUPPORTED])), engine, application_id,
                      profile)  # fmt: skip
    [answer] = _answers(engine)
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.get_one(DraftAnswer, answer.id).status = "rejected"
    runner = AgentRunner(FakeBackend([_long("4", 201), _long("4", 120), SUPPORTED]))

    with pytest.raises(DraftingError, match="201 words, more than 200"):
        redraft_answer(runner, engine, answer.id, "Plus précis.", profile)

    assert [(a.text, a.status) for a in _answers(engine)] == [(SENTENCE, "rejected")]
    redraft_answer(runner, engine, answer.id, "Plus précis.", profile)
    assert [len(a.text.split()) for a in _answers(engine)] == [120]


@pytest.mark.parametrize("field", [JOB, MESSAGE_FIELD], ids=["text", "message"])
def test_a_short_field_and_a_message_keep_their_own_rules_not_the_200_words(
    engine: Engine, profile: Profile, field: dict[str, Any]
):
    application_id = _application(engine, [*IDENTITY, field])
    backend = FakeBackend([_long("4", 201), SUPPORTED])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    assert _get(engine, application_id).state == "drafted"
    prompt = " ".join(backend.specs[0].system_prompt.split())
    assert "at most 5 words" in prompt and "110 words at most in all" in prompt


def test_a_field_whose_max_chars_is_under_200_words_is_still_refused_over_it(
    engine: Engine, profile: Profile
):
    application_id = _application(engine, [*IDENTITY, {**QUESTION, "max_chars": 300}])
    runner = AgentRunner(FakeBackend([_long("4", 100)]))

    with pytest.raises(DraftingError, match="399 characters, more than 300"):
        draft_application(runner, engine, application_id, profile)

    assert (_get(engine, application_id).state, _answers(engine)) == ("form_captured", [])


@pytest.mark.parametrize(
    ("label", "words", "limit"),
    [("Why us? (100 words max)", 101, 100), ("Pourquoi nous ? 100 mots maximum", 101, 100),
     ("Why us? (250 words max)", 201, 200), ("Why us? (1,000 words max)", 201, 200),
     ("Question 2 (100 words max)", 101, 100), ("Motivation question (100 words max)", 101, 100),
     ("Why us? Max 100 words, min 50 words", 101, 100),
     ("Why us? 50 words minimum, 100 words maximum", 101, 100),
     ("Why us? No more than 100 words", 101, 100),
     ("Pourquoi nous ? Pas plus de 100 mots", 101, 100),
     ("Why us? 50 words min 100 words max", 101, 100),
     ("Why us? min 50 words max 100 words", 101, 100),
     ("Motivation (1 100 mots max)", 201, 200), ("Question 2 100 words max", 101, 100),
     ("Why us? max 100 words 50 words min", 101, 100),
     ("Why us? min 50 words 100 words max", 101, 100),
     ("Why us? A maximum of 100 words", 101, 100),
     ("Why us? Max 100 words. Min 50 words", 101, 100),
     ("Why us? 50 words. Max 100 words", 101, 100), ("Why us? (100-word limit)", 101, 100),
     ("Why us? Under 100 words", 101, 100), ("Why us? Not over 100 words", 101, 100)],
    ids=["100-words", "100-mots", "250-words", "1000-words", "numbered-question",
         "question-then-limit", "max-then-min", "min-then-max", "no-more-than", "pas-plus-de",
         "unpunctuated-min-after", "unpunctuated-min-before", "1-100-mots",
         "unpunctuated-numbered-question", "mixed-max-before", "mixed-min-before",
         "a-maximum-of", "max-then-min-sentences", "bare-then-max-sentences", "word-limit",
         "under", "not-over"],
)  # fmt: skip
def test_a_limit_in_words_in_the_label_refuses_over_the_lower_of_it_and_200(
    engine: Engine, profile: Profile, label: str, words: int, limit: int
):
    application_id = _application(engine, [*IDENTITY, _field(label, "textarea")])
    runner = AgentRunner(FakeBackend([_long("4", words), _long("4", limit), SUPPORTED]))

    with pytest.raises(DraftingError, match=f"{words} words, more than {limit}"):
        draft_application(runner, engine, application_id, profile)

    assert (_get(engine, application_id).state, _answers(engine)) == ("form_captured", [])
    draft_application(runner, engine, application_id, profile)  # at the limit, it passes
    assert _get(engine, application_id).state == "drafted"


@pytest.mark.parametrize(
    "label",
    [
        "Why us? (minimum 100 words)",
        "Pourquoi nous ? Au moins 100 mots",
        "Why us? 100 words min",
        "Why us? 100 words minimum, 300 words maximum",
        "Why us? (Min. 100 words)",
        "Why us? Minimum: 100 words",
        "Why us? 100 words (minimum)",
        "Why us? A minimum of 100 words",
        "Why us? 100 words or more",
        "Why us? No fewer than 100 words",
        "Pourquoi nous ? Pas moins de 100 mots",
        "Why us? 300 words. Minimum 100 words",
        "Why us? 300 words. At least 100 words",
        "Why us? (100+ words)",
        "Why us? 100 words required",
        "Why us? Not under 100 words",
        "Why us? It should not be under 100 words",
        "Why us? Minimum word limit: 100 words",
        "Why us? Don't go under 100 words",
    ],
    ids=[
        "minimum-before",
        "au-moins",
        "min-after",
        "min-then-a-max-over-it",
        "min-dot",
        "minimum-colon",
        "minimum-in-brackets",
        "a-minimum-of",
        "or-more",
        "no-fewer-than",
        "pas-moins-de",
        "bare-then-minimum",
        "bare-then-at-least",
        "100-plus",
        "unknown-wording",
        "not-under",
        "negation-apart-from-its-bound",
        "two-bounds-one-number",
        "contracted-negation",
    ],
)
def test_a_number_of_words_the_label_does_not_state_as_a_maximum_is_no_limit(
    engine: Engine, profile: Profile, label: str
):
    application_id = _application(engine, [*IDENTITY, _field(label, "textarea")])

    draft_application(AgentRunner(FakeBackend([_long("4", 150), SUPPORTED])), engine,
                      application_id, profile)  # fmt: skip

    assert _get(engine, application_id).state == "drafted"


SALARY = {**_field("Quelles sont vos prétentions salariales ?", "textarea"), "required": True}  # 5
ADDRESS = _field("Adresse", "textarea")  # field 5, optional
NO_SALARY = "Les faits ne donnent pas de prétentions salariales."
WITH_MISSING = _result({"answers": {"4": _sentences("F3"), "5": {"missing": NO_SALARY}}})


def test_a_question_no_fact_answers_is_stored_missing_with_its_reason_and_no_text(
    engine: Engine, profile: Profile
):
    application_id = _application(engine, [*IDENTITY, QUESTION, SALARY])
    backend = FakeBackend([WITH_MISSING, SUPPORTED])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    answered, missing = _answers(engine)
    assert (answered.field_index, answered.text, answered.status) == (4, SENTENCE, "pending")
    assert (missing.field_index, missing.label, missing.kind) == (5, SALARY["label"], "question")
    assert (missing.status, missing.text, missing.missing, missing.sentences) == (
        "missing", "", NO_SALARY, [],
    )  # fmt: skip
    assert missing.judge_issues == []  # nothing to judge: no warning
    assert '{"missing": ...}' in backend.specs[0].system_prompt
    assert _get(engine, application_id).state == "drafted"


def test_a_missing_answer_on_an_optional_field_is_stored_cleared_and_a_required_one_stays_missing(
    engine: Engine, profile: Profile
):
    optional = _application(engine, [*IDENTITY, QUESTION, ADDRESS])
    required = _application(engine, [*IDENTITY, QUESTION, SALARY])
    backend = FakeBackend([WITH_MISSING, SUPPORTED, WITH_MISSING, SUPPORTED])

    draft_application(AgentRunner(backend), engine, optional, profile)
    draft_application(AgentRunner(backend), engine, required, profile)

    by_application = {a.application_id: a for a in _answers(engine) if a.field_index == 5}
    cleared, missing = by_application[optional], by_application[required]
    assert (cleared.status, cleared.text, cleared.sentences) == ("cleared", "", [])
    assert (missing.status, missing.text, missing.missing) == ("missing", "", NO_SALARY)
    assert cleared.judge_issues == []


def test_a_failed_drafting_stores_nothing_and_its_retry_drafts_once(data_dir: Path, engine: Engine):
    application_id = _application(engine, [*IDENTITY, QUESTION, SALARY])
    failure = AgentError("drafting", FailureKind.TIMEOUT)
    backend = FakeBackend([failure, WITH_MISSING, SUPPORTED])
    url = f"/api/applications/{application_id}/draft"

    with _client_on(data_dir, backend) as (client, _):
        failed = client.post(url)
        application, stored = _get(engine, application_id), _answers(engine)
        retried = client.post(url)

    assert failed.status_code == 202
    assert (application.state, stored) == ("form_captured", [])
    assert application.draft_error == "agent drafting failed: timeout"
    assert retried.status_code == 202
    assert [(a.field_index, a.status) for a in _answers(engine)] == [(4, "pending"), (5, "missing")]
    assert [spec.name for spec in backend.specs] == ["drafting", "drafting", "drafting_judge"]
    assert (_get(engine, application_id).state, _get(engine, application_id).draft_error) == (
        "drafted", None,
    )  # fmt: skip
