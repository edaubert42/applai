"""Générer: on a by-hand application, the candidate generates the letter, or one answer, then
rewrites it as in Correct. The real app on a real database; the models are mocked."""

import hashlib
import io
import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from letters import padded
from pypdf import PdfReader
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.app import create_app
from applai.apply.by_hand import LETTER_LABEL, NOT_BY_HAND
from applai.database import open_database
from applai.models import AgentRun, Application, DraftAnswer, Offer, WritingRule
from applai.profile import load_profile
from applai.texts.drafting import CHARS_PROMPT, DRAFTING_MODEL, WRITTEN_PROMPT, drafting_spec
from applai.texts.drafting_judge import JUDGE_MODEL
from applai.watch.scan import Watch

NOON = datetime(2026, 11, 20, 12, 0)
F1 = "Je suis data engineer depuis six ans."
F3 = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
OTHER = "J'ai bâti une prévision utilisée par 120 entrepôts chez Pivoine Analytics."
WHY = "Pourquoi Pivoine Analytics ?"
UNSUPPORTED = "Les faits ne disent pas où."
LETTER = (f"{F1} Pivoine Analytics m'intéresse.", F3, OTHER)
ASK_LETTER = {"kind": "cover_letter", "language": "fr"}
ASK_WHY = {"kind": "question", "label": WHY, "max_chars": 300, "language": "fr"}
DRAFTED = Usage(model=DRAFTING_MODEL, duration_ms=9000, input_tokens=4000, output_tokens=600)
JUDGED = Usage(model=JUDGE_MODEL, duration_ms=1000, input_tokens=500, output_tokens=50)


def _letter(*texts: str, fact: str = "F1") -> AgentResult:
    paragraphs = padded([[{"text": text, "facts": [fact]}] for text in texts])
    return AgentResult(
        output={"answers": {}, "formal": False, "cover_letter": paragraphs}, usage=DRAFTED
    )


def _answer(field: int, text: str, fact: str = "F3") -> AgentResult:
    answers = {str(field): [{"text": text, "facts": [fact]}]}
    return AgentResult(output={"answers": answers}, usage=DRAFTED)


def _judge(*supported: bool) -> AgentResult:
    verdicts = [{"supported": s, "reason": None if s else UNSUPPORTED} for s in supported]
    return AgentResult(output={"verdicts": verdicts}, usage=JUDGED)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    write_profile_without_cv_sources(tmp_path)
    engine = open_database(tmp_path)
    yield engine
    engine.dispose()


def _client(data_dir: Path, backend: FakeBackend) -> TestClient:
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)
    return TestClient(app, base_url="http://127.0.0.1")


def _application(
    engine: Engine, by_hand: bool = True, state: str = "created", url: str | None = None
) -> int:
    """A fictional Pivoine Analytics application, by hand or not, its offer in French: its id."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=url or f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer H/F", company="Pivoine Analytics",
                      description="Pivoine Analytics aide les bibliothèques à prêter mieux.",
                      state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state,
                                  by_hand_at=NOON if by_hand else None)  # fmt: skip
        session.add(application)
        session.flush()
        return application.id


def _generate(client: TestClient, application_id: int, **body: Any) -> Any:
    return client.post(f"/api/applications/{application_id}/generate", json=body)


def _get(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def _answers(engine: Engine, application_id: int) -> list[DraftAnswer]:
    with Session(engine) as session:
        query = select(DraftAnswer).where(DraftAnswer.application_id == application_id)
        return list(session.scalars(query.order_by(DraftAnswer.field_index)))


def _drafting_specs(backend: FakeBackend) -> list[dict[str, Any]]:
    return [json.loads(spec.input) for spec in backend.specs if spec.name == "drafting"]


def test_a_letter_is_stored_citing_validated_facts_with_the_judges_warnings_and_its_pdf_in_english(
    tmp_path: Path, engine: Engine
):
    application_id = _application(engine)
    with Session(engine) as session, session.begin():
        session.add(WritingRule(user_id=1, application_id=None, passage="", text="Sois bref."))
    backend = FakeBackend([_letter(*LETTER), _judge(True, True, False)])

    with _client(tmp_path, backend) as client:
        generated = _generate(client, application_id, kind="cover_letter", language="en")
        draft = client.get(f"/api/applications/{application_id}/draft").json()
        pdf = client.get(f"/api/applications/{application_id}/files/cover_letter")

    assert generated.status_code == 200, generated.text
    [letter] = draft["answers"]
    assert (letter["kind"], letter["status"]) == ("cover_letter", "pending")
    assert letter["text"].startswith(f"Dear Hiring Team,\n\n{F1}")
    assert [fact["id"] for s in letter["sentences"] for fact in s["facts"]] == ["F1"] * 3
    assert letter["warnings"] == [f"judge_sentence:3 — {UNSUPPORTED}"]
    [sent] = _drafting_specs(backend)
    assert (sent["language"], sent["questions"]) == ("en", [])
    assert sent["writing_rules"] == [{"passage": "", "text": "Sois bref."}]
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert "Cover_letter_Jeanne_Dupont.pdf" in pdf.headers["content-disposition"]
    text = PdfReader(io.BytesIO(pdf.content)).pages[0].extract_text()
    assert "Subject: Data engineer" in text and "20 November 2026" in text
    application = _get(engine, application_id)
    assert (application.state, application.copilot_language) == ("created", "en")


def test_a_by_hand_workday_offers_letter_subject_names_the_reference_in_its_url(
    tmp_path: Path, engine: Engine
):
    url = (
        "https://brightwave.wd3.myworkdayjobs.com/en-US/careers/job/Paris/Data-Intern_REQ-20012345"
    )
    application_id = _application(engine, url=url)
    backend = FakeBackend([_letter(*LETTER), _judge(True, True, True)])

    with _client(tmp_path, backend) as client:
        _generate(client, application_id, **ASK_LETTER)
        pdf = client.get(f"/api/applications/{application_id}/files/cover_letter")

    text = " ".join(PdfReader(io.BytesIO(pdf.content)).pages[0].extract_text().split())
    assert "Objet : Data engineer (réf. REQ-20012345)" in text


def test_a_french_letter_is_served_as_lettre_de_motivation(tmp_path: Path, engine: Engine):
    application_id = _application(engine)
    backend = FakeBackend([_letter(*LETTER), _judge(True, True, True)])

    with _client(tmp_path, backend) as client:
        _generate(client, application_id, **ASK_LETTER)
        pdf = client.get(f"/api/applications/{application_id}/files/cover_letter")

    assert "Lettre_de_motivation_Jeanne_Dupont.pdf" in pdf.headers["content-disposition"]


def test_a_question_gets_an_answer_within_its_limit_a_second_adds_one_the_same_replaces_it(
    tmp_path: Path, engine: Engine
):
    application_id = _application(engine)
    project = "Votre projet le plus marquant ?"
    backend = FakeBackend([_answer(0, F3), _judge(True), _answer(1, F1, "F1"), _judge(True),
                           _answer(0, OTHER), _judge(True)])  # fmt: skip

    with _client(tmp_path, backend) as client:
        first = _generate(client, application_id, **ASK_WHY)
        second = _generate(client, application_id, kind="question", label=project, language="fr")
        again = _generate(client, application_id, **ASK_WHY)

    assert [r.status_code for r in (first, second, again)] == [200, 200, 200]
    why, specs = {"field": 0, "label": WHY, "max_chars": 300}, backend.specs[::2]  # not the judge
    asked = [json.loads(spec.input)["questions"] for spec in specs]
    assert asked == [[why], [{"field": 1, "label": project, "max_chars": 600}], [why]]
    assert [CHARS_PROMPT in spec.system_prompt for spec in specs] == [True, True, True]
    answers = _answers(engine, application_id)
    assert [(a.label, a.text) for a in answers] == [(WHY, OTHER), (project, F1)]
    assert len(answers[0].text) <= 300
    assert [a["label"] for a in again.json()["answers"]] == [WHY, project]


def test_a_remark_rewrites_the_letter_and_keeping_it_stores_a_writing_rule(
    tmp_path: Path, engine: Engine
):
    application_id = _application(engine)
    rewritten = _letter(F3, OTHER, f"{F1} Pivoine Analytics m'attire.", fact="F3")
    backend = FakeBackend([_letter(*LETTER), _judge(True, True, True), rewritten,
                           _judge(True, True, True)])  # fmt: skip
    remark = {"passage": "m'intéresse", "text": "trop plat"}

    with _client(tmp_path, backend) as client:
        [letter] = _generate(client, application_id, **ASK_LETTER).json()["answers"]
        body = {"remarks": [{"answer_id": letter["id"], **remark}]}
        rewrite = client.post(f"/api/applications/{application_id}/rewrite", json=body)

    assert rewrite.status_code == 200, rewrite.text
    assert _answers(engine, application_id)[0].text.startswith(f"Madame, Monsieur,\n\n{F3}")
    assert _drafting_specs(backend)[1]["rejected"]["remarks"] == [remark]
    with Session(engine) as session:
        [rule] = session.scalars(select(WritingRule)).all()
    assert (rule.application_id, rule.passage, rule.text) == (application_id, *remark.values())
    assert _get(engine, application_id).state == "created"


@pytest.mark.parametrize(("by_hand", "state"), [(False, "drafted"), (True, "sent")],
                         ids=["not_by_hand", "sent"])  # fmt: skip
def test_generate_on_an_application_not_by_hand_or_sent_answers_409_and_nothing_moves(
    tmp_path: Path, engine: Engine, by_hand: bool, state: str
):
    application_id = _application(engine, by_hand, state)
    backend = FakeBackend([_letter(*LETTER), _judge(True, True, True)])

    with _client(tmp_path, backend) as client:
        refused = _generate(client, application_id, **ASK_LETTER)

    assert (refused.status_code, refused.json()["detail"]) == (409, NOT_BY_HAND)
    assert backend.specs == [] and _answers(engine, application_id) == []
    assert _get(engine, application_id).state == state


def test_a_by_hand_letter_is_edited_after_review_the_pdf_shows_the_edit_and_the_state_stays(
    tmp_path: Path, engine: Engine
):
    application_id = _application(engine, state="reviewed")
    backend = FakeBackend([_letter(*LETTER), _judge(True, True, True)])
    edited = f"Madame, Monsieur,\n\n{F1} Pivoine Analytics m'attire."

    with _client(tmp_path, backend) as client:
        [letter] = _generate(client, application_id, **ASK_LETTER).json()["answers"]
        url = f"/api/applications/{application_id}/draft/{letter['id']}"
        done = client.post(url, json={"decision": "edit", "text": edited})
        pdf = client.get(f"/api/applications/{application_id}/files/cover_letter")

    assert done.status_code == 200, done.text
    assert (done.json()["status"], done.json()["edited_text"]) == ("edited", edited)
    assert "m'attire" in PdfReader(io.BytesIO(pdf.content)).pages[0].extract_text()
    assert _get(engine, application_id).state == "reviewed"


@pytest.mark.parametrize("state", ["sent", "refused", "dropped"])
def test_a_by_hand_letter_is_not_edited_once_the_application_ended_and_nothing_changes(
    tmp_path: Path, engine: Engine, state: str
):
    application_id = _application(engine, state=state)
    with Session(engine) as session, session.begin():
        session.add(DraftAnswer(user_id=1, application_id=application_id, kind="cover_letter",
                                field_index=0, label=LETTER_LABEL, sentences=[],
                                text="Madame, Monsieur,"))  # fmt: skip
    [letter] = _answers(engine, application_id)

    with _client(tmp_path, FakeBackend([])) as client:
        refused = client.post(
            f"/api/applications/{application_id}/draft/{letter.id}",
            json={"decision": "edit", "text": "Autre texte."},
        )

    assert refused.status_code == 409
    [kept] = _answers(engine, application_id)
    assert (kept.status, kept.edited_text) == ("pending", None)
    assert _get(engine, application_id).state == state


@pytest.mark.parametrize(
    ("failure", "outcome", "said"),
    [(AgentError("drafting", FailureKind.UNKNOWN, "code 1"), FailureKind.UNKNOWN.value, "code 1"),
     (_answer(0, OTHER, "F4"), "invalid_citation", "#F4"),
     (_answer(0, "x" * 301), "answer_too_long", "301 characters")],
    ids=["failed_run", "fact_to_confirm", "over_the_limit"],
)  # fmt: skip
def test_a_failure_records_the_error_keeps_the_previous_version_and_a_retry_runs_again(
    tmp_path: Path, engine: Engine, failure: AgentResult | Exception, outcome: str, said: str
):
    application_id = _application(engine)
    backend = FakeBackend([_answer(0, F3), _judge(True), failure, _answer(0, OTHER), _judge(True)])

    with _client(tmp_path, backend) as client:
        first = _generate(client, application_id, **ASK_WHY)
        failed = _generate(client, application_id, **{**ASK_WHY, "language": "en"})
        shown = client.get(f"/api/applications/{application_id}/draft").json()
        kept = [a.text for a in _answers(engine, application_id)]
        language = _get(engine, application_id).copilot_language
        retried = _generate(client, application_id, **ASK_WHY)

    assert (first.status_code, failed.status_code, retried.status_code) == (200, 502, 200)
    assert said in failed.json()["detail"] and shown["draft_error"] == failed.json()["detail"]
    assert (kept, language) == ([F3], "fr")  # the previous version, in its language
    assert retried.json()["draft_error"] is None
    assert [(a.label, a.text) for a in _answers(engine, application_id)] == [(WHY, OTHER)]
    assert _get(engine, application_id).state == "created"
    with Session(engine) as session:
        query = select(AgentRun.outcome).where(AgentRun.agent == "drafting")
        assert list(session.scalars(query.order_by(AgentRun.id))) == ["ok", outcome, "ok"]


def test_a_question_with_no_limit_is_stored_and_sent_with_600_characters(
    tmp_path: Path, engine: Engine
):
    application_id = _application(engine)
    backend = FakeBackend([_answer(0, F3), _judge(True)])

    with _client(tmp_path, backend) as client:
        generated = _generate(client, application_id, kind="question", label=WHY, language="fr")

    assert generated.status_code == 200, generated.text
    [field] = _get(engine, application_id).form_fields or []
    assert field == {"label": WHY, "type": "textarea", "max_chars": 600}
    [spec] = [spec for spec in backend.specs if spec.name == "drafting"]
    assert json.loads(spec.input)["questions"] == [{"field": 0, "label": WHY, "max_chars": 600}]
    assert spec.system_prompt.endswith(CHARS_PROMPT)


def test_an_answer_over_the_default_limit_is_refused_keeps_the_previous_and_a_retry_runs(
    tmp_path: Path, engine: Engine
):
    application_id = _application(engine)
    ask = {"kind": "question", "label": WHY, "language": "fr"}
    backend = FakeBackend([_answer(0, F3), _judge(True), _answer(0, "x" * 601), _answer(0, OTHER),
                           _judge(True)])  # fmt: skip

    with _client(tmp_path, backend) as client:
        first = _generate(client, application_id, **ask)
        failed = _generate(client, application_id, **ask)
        shown = client.get(f"/api/applications/{application_id}/draft").json()
        kept = [a.text for a in _answers(engine, application_id)]
        retried = _generate(client, application_id, **ask)

    assert (first.status_code, failed.status_code, retried.status_code) == (200, 502, 200)
    assert "601 characters, more than 600" in failed.json()["detail"]
    assert shown["draft_error"] == failed.json()["detail"] and kept == [F3]
    assert retried.json()["draft_error"] is None
    assert [(a.label, a.text) for a in _answers(engine, application_id)] == [(WHY, OTHER)]
    with Session(engine) as session:
        query = select(AgentRun.outcome).where(AgentRun.agent == "drafting")
        assert list(session.scalars(query.order_by(AgentRun.id))) == ["ok", "answer_too_long", "ok"]


def test_a_question_keeps_its_own_limit_and_the_letter_takes_none(tmp_path: Path, engine: Engine):
    application_id = _application(engine)
    backend = FakeBackend([_answer(0, F3), _judge(True), _letter(*LETTER),
                           _judge(True, True, True)])  # fmt: skip

    with _client(tmp_path, backend) as client:
        asked = _generate(client, application_id, **ASK_WHY)
        letter = _generate(client, application_id, **ASK_LETTER)

    assert (asked.status_code, letter.status_code) == (200, 200)
    assert _get(engine, application_id).form_fields == [
        {"label": WHY, "type": "textarea", "max_chars": 300},
        {"label": LETTER_LABEL, "type": "file"},
    ]
    specs = [spec for spec in backend.specs if spec.name == "drafting"]
    assert json.loads(specs[0].input)["questions"] == [{"field": 0, "label": WHY, "max_chars": 300}]
    assert CHARS_PROMPT not in specs[1].system_prompt


def test_a_question_is_sent_the_applications_other_texts_their_last_version(
    tmp_path: Path, engine: Engine
):
    application_id = _application(engine, state="drafted")  # where an answer takes an edit
    project, tools = "Votre plus belle réalisation ?", "Quels outils d'IA utilisez-vous ?"
    edited = "J'ai réduit de moitié le temps de calcul des prévisions."
    backend = FakeBackend([_letter(*LETTER), _judge(True, True, True), _answer(1, F3), _judge(True),
                           _answer(2, F1, "F1"), _judge(True)])  # fmt: skip

    with _client(tmp_path, backend) as client:
        [letter] = _generate(client, application_id, **ASK_LETTER).json()["answers"]
        answered = _generate(client, application_id, kind="question", label=project, language="fr")
        [_, answer] = answered.json()["answers"]
        decided = client.post(f"/api/applications/{application_id}/draft/{answer['id']}",
                              json={"decision": "edit", "text": edited})  # fmt: skip
        third = _generate(client, application_id, kind="question", label=tools, language="fr")

    assert (decided.status_code, third.status_code) == (200, 200)
    spec = [spec for spec in backend.specs if spec.name == "drafting"][-1]
    assert json.loads(spec.input)["written"] == [
        {"label": LETTER_LABEL, "text": letter["text"]},
        {"label": project, "text": edited},
    ]
    assert WRITTEN_PROMPT in spec.system_prompt


@pytest.mark.parametrize("ask", [ASK_LETTER, ASK_WHY], ids=["letter", "question"])
def test_the_first_text_of_an_application_is_sent_nothing_written(
    tmp_path: Path, engine: Engine, ask: dict[str, Any]
):
    application_id = _application(engine)
    drafted = _letter(*LETTER) if ask is ASK_LETTER else _answer(0, F3)
    backend = FakeBackend([drafted, _judge(True, True, True)])

    with _client(tmp_path, backend) as client:
        assert _generate(client, application_id, **ask).status_code == 200

    [spec] = [spec for spec in backend.specs if spec.name == "drafting"]
    assert "written" not in json.loads(spec.input)
    assert WRITTEN_PROMPT not in spec.system_prompt


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_drafting_spec_as_the_bench_and_the_pipeline_call_it_is_todays_byte_for_byte():
    profile = load_profile(Path(__file__).parents[1] / "demo" / "candidate")
    offer: dict[str, str | None] = {
        "title": "Data engineer H/F",
        "company": "Pivoine Analytics",
        "description": "Pivoine Analytics aide les bibliothèques.",
    }
    fields = [{"label": WHY, "type": "textarea"}, {"label": "Poste actuel", "type": "text"},
              {"label": "Lettre de motivation", "type": "file"}]  # fmt: skip
    edits = [{"label": WHY, "before": F3, "after": OTHER}]
    rules = [{"passage": "", "text": "Sois bref."}]

    bench = drafting_spec(offer, fields, [0, 1], 2, profile, edits=edits)
    pipeline = drafting_spec(offer, fields, [0, 1], 2, profile, writing_rules=rules, edits=edits,
                             language="en")  # fmt: skip

    assert [_digest(bench.system_prompt), _digest(bench.input)] == [
        "9b90086792aeb56d6f22372a16ce43ca8228935630205f2b01b1c696cf975e11",  # formal (#945)
        "4e15ee030ccc0bf89d2286f76a23fe8af17dfbf55295cc9d1982cb3bc63f9e96",
    ]
    assert [_digest(pipeline.system_prompt), _digest(pipeline.input)] == [
        "a2420adbf69749a34de4b71903b2650f0a7695a6b2062d985f019333f961b973",
        "b12e5f90a3c0a3bbbbf1b3f3819175bcf32f35f156e0d0a04cc599001d0a9af6",
    ]


def test_a_rewrite_of_an_answer_keeps_its_limit_and_is_sent_the_other_texts(
    tmp_path: Path, engine: Engine
):
    application_id = _application(engine)
    backend = FakeBackend([_letter(*LETTER), _judge(True, True, True), _answer(1, F3), _judge(True),
                           _answer(1, OTHER), _judge(True)])  # fmt: skip

    with _client(tmp_path, backend) as client:
        [letter] = _generate(client, application_id, **ASK_LETTER).json()["answers"]
        answered = _generate(client, application_id, kind="question", label=WHY, language="fr")
        [_, answer] = answered.json()["answers"]
        body = {"remarks": [{"answer_id": answer["id"], "passage": "120", "text": "trop vague"}]}
        rewrite = client.post(f"/api/applications/{application_id}/rewrite", json=body)

    assert rewrite.status_code == 200, rewrite.text
    spec = [spec for spec in backend.specs if spec.name == "drafting"][-1]
    sent = json.loads(spec.input)
    assert sent["questions"] == [{"field": 1, "label": WHY, "max_chars": 600}]
    assert sent["written"] == [{"label": LETTER_LABEL, "text": letter["text"]}]
    assert CHARS_PROMPT in spec.system_prompt and WRITTEN_PROMPT in spec.system_prompt
    assert _answers(engine, application_id)[1].text == OTHER


def test_two_generations_at_once_run_one_and_refuse_the_other(tmp_path: Path, engine: Engine):
    application_id = _application(engine)
    hold = threading.Event()
    backend = FakeBackend([_letter(*LETTER), _judge(True, True, True)], hold)

    with _client(tmp_path, backend) as client, ThreadPoolExecutor() as pool:
        running = pool.submit(_generate, client, application_id, **ASK_LETTER)
        try:
            assert backend.started.wait(10)
            duplicate = _generate(client, application_id, **ASK_LETTER)
        finally:
            hold.set()
        assert (running.result(10).status_code, duplicate.status_code) == (200, 409)

    assert len(_drafting_specs(backend)) == 1 and len(_answers(engine, application_id)) == 1
