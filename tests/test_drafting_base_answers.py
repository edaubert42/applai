"""Drafting: a salary or start date question is answered by code from the base answers."""

import json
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
from applai.models import Application, DraftAnswer, Offer
from applai.profile import BaseAnswer, Profile, load_profile
from applai.texts.drafting import DRAFTING_MODEL, DraftingError, draft_application
from applai.texts.drafting_base import base_answer
from applai.texts.drafting_judge import JUDGE_MODEL
from applai.watch.scan import Watch

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
WHY = "Pourquoi Pivoine Analytics ?"
SIX_YEARS = "Je suis data engineer depuis six ans."
SALARY = BaseAnswer(fr="Entre 52 000 et 56 000 euros bruts par an.",
                    en="Between 52,000 and 56,000 euros gross a year.")  # fmt: skip
SALARY_LABELS = [
    ("Prétentions salariales", "fr"), ("Salaire souhaité", "fr"),
    ("What are your salary expectations?", "en"), ("Expected salary", "en"),
]  # fmt: skip
START_LABELS = [
    ("Date de disponibilité", "fr"), ("Préavis", "fr"),
    ("Potential Start Date", "en"), ("Notice period", "en"),
    ("When would you be available to start?", "en"), ("Available from", "en"),
    ("Earliest start", "en"), ("À partir de quand êtes-vous disponible ?", "fr"),
    ("Quand pouvez-vous commencer ?", "fr"), ("Disponible à partir de", "fr"),
]  # fmt: skip


def _field(label: str, kind: str = "textarea") -> dict[str, Any]:
    return {"label": label, "type": kind, "required": True, "options": []}


def _drafting(answers: dict[str, Any]) -> AgentResult:
    usage = Usage(model=DRAFTING_MODEL, duration_ms=9000, input_tokens=4000, output_tokens=600)
    return AgentResult(output={"answers": answers}, usage=usage)


def _supported(count: int = 1) -> AgentResult:
    usage = Usage(model=JUDGE_MODEL, duration_ms=1000, input_tokens=500, output_tokens=50)
    return AgentResult(output={"verdicts": [{"supported": True, "reason": None}] * count},
                       usage=usage)  # fmt: skip


def _why(index: int) -> AgentResult:  # the agent's answer to WHY, at that field
    return _drafting({str(index): [{"text": SIX_YEARS, "facts": ["F1"]}]})


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_profile_without_cv_sources(tmp_path)
    return tmp_path


@pytest.fixture
def profile() -> Profile:
    """The demo profile, its availability among its base answers, with a salary expected."""
    demo = load_profile(DEMO_DIR)
    answers = {**demo.base_answers, "salary_expectation": SALARY}
    return demo.model_copy(update={"base_answers": answers})


def _application(engine: Engine, fields: list[dict[str, Any]], **more: Any) -> int:
    """A form_captured application of the fictional Pivoine Analytics; its id."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer", company="Pivoine Analytics",
                      description="Pivoine Analytics suit les prêts des bibliothèques.",
                      state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state="form_captured",
                                  form_fields=fields, **more)  # fmt: skip
        session.add(application)
        session.flush()
        return application.id


def _answers(engine: Engine) -> list[DraftAnswer]:
    with Session(engine) as session:
        return list(session.scalars(select(DraftAnswer).order_by(DraftAnswer.field_index)))


def _asked(backend: FakeBackend) -> list[str]:
    """The labels of the questions the drafting agent was sent."""
    specs = [spec for spec in backend.specs if spec.name == "drafting"]
    return [q["label"] for spec in specs for q in json.loads(spec.input)["questions"]]


def _copied_from_base(
    engine: Engine, profile: Profile, label: str, kind: str, name: str, language: str
) -> None:
    application_id = _application(engine, [_field(label, kind), _field(WHY)])
    backend = FakeBackend([_why(1), _supported()])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    based, why = _answers(engine)
    expected = getattr(profile.base_answers[name], language)
    assert (based.label, based.text, based.base_answer) == (label, expected, name)
    assert (based.sentences, based.agent_run_id, based.status) == ([], None, "pending")
    assert (based.judge_issues, why.text, why.base_answer) == ([], SIX_YEARS, None)
    assert _asked(backend) == [WHY]


@pytest.mark.parametrize("kind", ["text", "textarea"])
@pytest.mark.parametrize(("label", "language"), SALARY_LABELS)
def test_a_salary_question_gets_the_salary_base_answer_in_its_language_not_the_agent(
    engine: Engine, profile: Profile, label: str, language: str, kind: str
):
    _copied_from_base(engine, profile, label, kind, "salary_expectation", language)


@pytest.mark.parametrize("kind", ["text", "textarea"])
@pytest.mark.parametrize(("label", "language"), START_LABELS)
def test_a_start_date_or_notice_question_gets_the_availability_base_answer(
    engine: Engine, profile: Profile, label: str, language: str, kind: str
):
    _copied_from_base(engine, profile, label, kind, "availability", language)


def test_base_answer_gives_the_availability_for_when_one_is_available_to_start(profile: Profile):
    availability = profile.base_answers["availability"]

    asked = base_answer("When would you be available to start?", profile, None)

    assert asked == ("availability", availability.en)
    assert base_answer("Are you available for travel?", profile, None) is None
    assert base_answer("Availability for interviews", profile, None) is not None


def test_the_base_answer_comes_in_the_language_the_candidate_chose(
    engine: Engine, profile: Profile
):
    application_id = _application(engine, [_field("Expected salary")], copilot_language="fr")
    backend = FakeBackend([])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    [based] = _answers(engine)
    assert (based.text, backend.specs) == (SALARY.fr, [])


def test_corriger_shows_the_base_answer_marked_with_no_fact_and_the_candidate_edits_it(
    data_dir: Path, engine: Engine, profile: Profile
):
    application_id = _application(engine, [_field("Prétentions salariales"), _field(WHY)])
    draft_application(AgentRunner(FakeBackend([_why(1), _supported()])), engine, application_id,
                      profile)  # fmt: skip
    based = _answers(engine)[0].id
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(FakeBackend([])), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    url = f"/api/applications/{application_id}/draft"
    edited = "Autour de 55 000 euros bruts par an."

    with TestClient(app, base_url="http://127.0.0.1") as client:
        shown = client.get(url).json()["answers"]
        edit = client.post(f"{url}/{based}", json={"decision": "edit", "text": edited})

    assert [a["base_answer"] for a in shown] == ["salary_expectation", None]
    assert (shown[0]["text"], shown[0]["sentences"], shown[0]["warnings"]) == (SALARY.fr, [], [])
    assert (shown[0]["status"], shown[1]["sentences"][0]["facts"][0]["id"]) == ("pending", "F1")
    assert edit.status_code == 200
    assert (edit.json()["status"], edit.json()["edited_text"]) == ("edited", edited)
    assert edit.json()["base_answer"] == "salary_expectation"


def test_with_no_such_base_answer_the_question_goes_to_the_agent(engine: Engine):
    demo = load_profile(DEMO_DIR)  # its base answers have no salary_expectation
    application_id = _application(engine, [_field("Prétentions salariales")])
    missing = _drafting({"0": {"missing": "Les faits ne donnent pas de salaire."}})
    backend = FakeBackend([missing])

    draft_application(AgentRunner(backend), engine, application_id, demo)

    [answer] = _answers(engine)
    assert _asked(backend) == ["Prétentions salariales"]
    assert (answer.status, answer.base_answer, answer.agent_run_id is not None) == (
        "missing", None, True,
    )  # fmt: skip


@pytest.mark.parametrize("label", ["Salaire actuel", "Current salary"])
def test_a_current_salary_question_is_not_answered_by_the_base_answer(
    engine: Engine, profile: Profile, label: str
):
    application_id = _application(engine, [_field(label)])
    missing = _drafting({"0": {"missing": "Les faits ne donnent pas de salaire actuel."}})
    backend = FakeBackend([missing])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    [answer] = _answers(engine)
    assert _asked(backend) == [label]
    assert (answer.status, answer.base_answer, answer.text) == ("missing", None, "")


def test_a_failed_run_stores_no_base_answer_either_and_a_retry_stores_each_once(
    engine: Engine, profile: Profile
):
    application_id = _application(engine, [_field("Préavis"), _field(WHY)])
    error = AgentError("drafting", FailureKind.UNKNOWN, "code 1")
    backend = FakeBackend([error, _why(1), _supported()])

    with pytest.raises(AgentError):
        draft_application(AgentRunner(backend), engine, application_id, profile)
    with Session(engine) as session:
        failed = session.get_one(Application, application_id)
        assert (failed.state, failed.draft_error is not None) == ("form_captured", True)
    assert _answers(engine) == []
    draft_application(AgentRunner(backend), engine, application_id, profile)
    with pytest.raises(DraftingError):  # drafted already: nothing is stored twice
        draft_application(AgentRunner(backend), engine, application_id, profile)

    assert [(a.label, a.base_answer) for a in _answers(engine)] == [
        ("Préavis", "availability"), (WHY, None),
    ]  # fmt: skip


def test_a_rejected_base_answer_drafted_again_by_the_agent_is_no_longer_marked(
    data_dir: Path, engine: Engine, profile: Profile
):
    application_id = _application(engine, [_field("Préavis")])
    draft_application(AgentRunner(FakeBackend([])), engine, application_id, profile)
    [based] = _answers(engine)
    missing = _drafting({"0": {"missing": "Les faits ne donnent pas de préavis."}})
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(FakeBackend([missing])),
                  ms_client_id=None)  # fmt: skip
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        res = client.post(f"/api/applications/{application_id}/draft/{based.id}",
                          json={"decision": "reject", "reason": "Trois mois, pas un."})  # fmt: skip

    assert res.status_code == 200
    [redrafted] = _answers(engine)
    assert (redrafted.status, redrafted.base_answer, redrafted.text) == ("missing", None, "")


def test_an_instruction_alone_rewrites_the_drafted_answers_not_the_base_answer(
    data_dir: Path, engine: Engine, profile: Profile
):
    application_id = _application(engine, [_field("Préavis"), _field(WHY)])
    draft_application(AgentRunner(FakeBackend([_why(1), _supported()])), engine, application_id,
                      profile)  # fmt: skip
    rewritten = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
    backend = FakeBackend([_drafting({"1": [{"text": rewritten, "facts": ["F3"]}]}),
                           _supported()])  # fmt: skip
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        res = client.post(f"/api/applications/{application_id}/rewrite",
                          json={"instruction": "ton plus direct"})  # fmt: skip

    assert res.status_code == 200
    assert _asked(backend) == [WHY]
    based, why = _answers(engine)
    assert (based.text, based.base_answer, why.text) == (
        profile.base_answers["availability"].fr, "availability", rewritten,
    )  # fmt: skip


def test_a_base_answer_over_its_fields_max_chars_is_not_copied_but_goes_to_the_agent(
    engine: Engine, profile: Profile
):
    field = {**_field("Prétentions salariales", "text"), "max_chars": 10}
    application_id = _application(engine, [field])
    missing = _drafting({"0": {"missing": "Les faits ne donnent pas de salaire."}})
    backend = FakeBackend([missing])

    draft_application(AgentRunner(backend), engine, application_id, profile)

    [answer] = _answers(engine)
    assert _asked(backend) == ["Prétentions salariales"]
    assert (answer.status, answer.base_answer, answer.text) == ("missing", None, "")
