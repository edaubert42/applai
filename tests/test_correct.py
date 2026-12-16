"""Correct: the candidate accepts, edits or rejects each drafted answer, then closes the gate."""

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
from letters import padded
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.form.filling import plan_fill
from applai.models import (
    AgentRun,
    Application,
    DraftAnswer,
    Label,
    Offer,
    StateChange,
    WritingRule,
)
from applai.profile import load_profile
from applai.texts.drafting import DRAFTING_MODEL, SYSTEM_PROMPT, draft_application
from applai.texts.drafting_judge import JUDGE_MODEL
from applai.watch.scan import Watch

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
F1 = "Six years as a data engineer, at Brindille Logistique then at Ventolune Énergie."
F3 = "Built the delivery-time forecast used by 120 warehouses at Brindille Logistique."
WHY = "Pourquoi Pivoine Analytics ?"
PROJECT = "Votre projet le plus marquant ?"
FIELDS: list[dict[str, Any]] = [
    {"label": label, "type": "textarea", "required": True, "options": []}
    for label in (WHY, PROJECT)
]
SIX_YEARS = "Je suis data engineer depuis six ans."
FORECAST = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
REDRAFTED = "J'ai bâti une prévision utilisée par 120 entrepôts."
REASON = "Parle du projet de prévision, pas de mon parcours."


def _result(answers: dict[str, list[dict[str, Any]]]) -> AgentResult:
    usage = Usage(model=DRAFTING_MODEL, duration_ms=9000, input_tokens=4000, output_tokens=600)
    return AgentResult(output={"answers": answers}, usage=usage)


DRAFTED = _result({"0": [{"text": f"{SIX_YEARS} (#F1)", "facts": ["F1"]}],
                   "1": [{"text": SIX_YEARS, "facts": ["F1"]}]})  # fmt: skip
REDRAFT = _result({"1": [{"text": REDRAFTED, "facts": ["F3"]}]})


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_profile_without_cv_sources(tmp_path)
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    engine = open_database(data_dir)
    yield engine
    engine.dispose()


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend([REDRAFT])


@pytest.fixture
def client(data_dir: Path, engine: Engine, backend: FakeBackend) -> Iterator[TestClient]:
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _drafted(engine: Engine, fields: list[dict[str, Any]] = FIELDS) -> tuple[int, list[int]]:
    """A fictional Pivoine Analytics application drafted by a mocked Opus: its id, its answers'."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer", company="Pivoine Analytics",
                      state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state="form_captured",
                                  form_fields=fields)  # fmt: skip
        session.add(application)
        session.flush()
        application_id = application.id
    runner = AgentRunner(FakeBackend([DRAFTED]))
    rows = draft_application(runner, engine, application_id, load_profile(DEMO_DIR))
    return application_id, [row.id for row in rows]


def _answer(engine: Engine, answer_id: int) -> DraftAnswer:
    with Session(engine) as session:
        return session.get_one(DraftAnswer, answer_id)


def _labels(engine: Engine) -> list[Label]:
    with Session(engine) as session:
        return list(session.scalars(select(Label).order_by(Label.id)))


def test_the_draft_shows_each_answer_with_its_sentences_facts_and_status(
    engine: Engine, client: TestClient
):
    application_id, [why, _] = _drafted(engine)

    draft = client.get(f"/api/applications/{application_id}/draft")

    assert draft.status_code == 200
    body = draft.json()
    assert (body["company"], body["state"], body["resolved"]) == (
        "Pivoine Analytics", "drafted", False,
    )  # fmt: skip
    first = body["answers"][0]
    assert (first["id"], first["label"], first["text"], first["status"]) == (
        why, WHY, SIX_YEARS, "pending",
    )  # fmt: skip
    assert first["sentences"] == [{"text": SIX_YEARS, "facts": [{"id": "F1", "text": F1}]}]
    assert first["edited_text"] is None
    assert client.get("/api/applications/999/draft").status_code == 404


TEN_YEARS = "F1 says six years, not ten."


def _judged(engine: Engine, answer_id: int, issues: list[dict[str, Any]] | None) -> None:
    """Give the answer two sentences, and what the judge flagged in them."""
    with Session(engine) as session, session.begin():
        answer = session.get_one(DraftAnswer, answer_id)
        answer.sentences = [{"text": SIX_YEARS, "facts": ["F1"]},
                            {"text": FORECAST, "facts": ["F3"]}]  # fmt: skip
        answer.judge_issues = issues


@pytest.mark.parametrize(
    ("issues", "warnings"),
    [
        ([{"sentence": 1, "reason": TEN_YEARS}], [f"judge_sentence:2 — {TEN_YEARS}"]),
        ([], []),
        (None, ["not_judged"]),
    ],
    ids=["flagged", "checked-clean", "not-checked"],
)
def test_each_answer_shows_what_the_judge_flagged_or_that_it_was_not_checked(
    engine: Engine,
    client: TestClient,
    issues: list[dict[str, Any]] | None,
    warnings: list[str],
):
    application_id, [why, _] = _drafted(engine)
    _judged(engine, why, issues)

    draft = client.get(f"/api/applications/{application_id}/draft")

    assert draft.status_code == 200
    assert draft.json()["answers"][0]["warnings"] == warnings


def test_a_flag_without_a_reason_still_names_its_sentence(engine: Engine, client: TestClient):
    application_id, [why, _] = _drafted(engine)
    _judged(engine, why, [{"sentence": 0, "reason": None}])

    answer = client.get(f"/api/applications/{application_id}/draft").json()["answers"][0]

    assert answer["warnings"] == ["judge_unsupported:1"]


def test_the_candidate_may_accept_answers_the_judge_flagged_and_close_the_gate(
    engine: Engine, client: TestClient
):
    application_id, answers = _drafted(engine)
    url = f"/api/applications/{application_id}"
    for answer_id in answers:
        _judged(engine, answer_id, [{"sentence": 1, "reason": TEN_YEARS}])

    accepted = [client.post(f"{url}/draft/{a}", json={"decision": "accept"}) for a in answers]
    checked = client.post(f"{url}/answers-checked")

    assert [r.status_code for r in accepted] == [200, 200]
    assert checked.status_code == 204


def test_accepting_records_a_label_and_editing_a_correction_with_a_word_diff(
    engine: Engine, client: TestClient
):
    application_id, [why, project] = _drafted(engine)
    url = f"/api/applications/{application_id}/draft"
    edited = "Je suis data engineer depuis six ans, dans la logistique."

    accepted = client.post(f"{url}/{why}", json={"decision": "accept"})
    changed = client.post(f"{url}/{project}", json={"decision": "edit", "text": edited,
                                                     "reason": "Plus précis."})  # fmt: skip

    assert (accepted.status_code, changed.status_code) == (200, 200)
    first, second = _labels(engine)
    assert (first.level, first.decision, first.correction, first.application_id) == (
        "answers", "accepted", False, application_id,
    )  # fmt: skip
    assert (second.level, second.decision, second.correction, second.note) == (
        "answers", "edited", True, "Plus précis.",
    )  # fmt: skip
    assert second.diff == [
        {"op": "equal", "text": "Je suis data engineer depuis six"},
        {"op": "delete", "text": "ans."},
        {"op": "insert", "text": "ans, dans la logistique."},
    ]
    assert _answer(engine, why).status == "accepted"
    answer = _answer(engine, project)
    assert (answer.status, answer.edited_text, answer.text) == ("edited", edited, SIX_YEARS)


def test_rejecting_an_answer_drafts_only_it_again_with_the_reason(
    engine: Engine, client: TestClient, backend: FakeBackend
):
    application_id, [why, project] = _drafted(engine)
    url = f"/api/applications/{application_id}/draft"
    client.post(f"{url}/{why}", json={"decision": "accept"})

    rejected = client.post(f"{url}/{project}", json={"decision": "reject", "reason": REASON})

    assert rejected.status_code == 200
    label = _labels(engine)[-1]
    assert (label.level, label.decision, label.correction, label.note) == (
        "answers", "rejected", True, REASON,
    )  # fmt: skip
    spec = backend.specs[0]  # then the judge's
    assert REASON in spec.input and PROJECT in spec.input and WHY not in spec.input
    answer = _answer(engine, project)
    assert (answer.status, answer.text, answer.sentences) == (
        "pending", REDRAFTED, [{"text": REDRAFTED, "facts": ["F3"]}],
    )  # fmt: skip
    assert rejected.json()["sentences"][0]["facts"] == [{"id": "F3", "text": F3}]
    sibling = _answer(engine, why)
    assert (sibling.status, sibling.text) == ("accepted", SIX_YEARS)


def test_a_redrafted_answer_is_judged_again_and_loses_the_old_texts_warnings(
    data_dir: Path, engine: Engine
):
    supported = AgentResult(output={"verdicts": [{"supported": True, "reason": None}]},
                            usage=Usage(model=JUDGE_MODEL, duration_ms=2000, input_tokens=900,
                                        output_tokens=80))  # fmt: skip
    backend = FakeBackend([REDRAFT, supported])
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    application_id, [_, project] = _drafted(engine)
    with Session(engine) as session, session.begin():  # the judge flagged the first text
        session.get_one(DraftAnswer, project).judge_issues = [{"sentence": 0, "reason": "Vague."}]

    with TestClient(app, base_url="http://127.0.0.1") as client:
        rejected = client.post(f"/api/applications/{application_id}/draft/{project}",
                               json={"decision": "reject", "reason": REASON})  # fmt: skip

    assert rejected.status_code == 200
    assert [spec.name for spec in backend.specs] == ["drafting", "drafting_judge"]
    assert REDRAFTED in backend.specs[1].input
    answer = _answer(engine, project)
    assert (answer.text, answer.judge_issues) == (REDRAFTED, [])


def test_a_rejected_answer_whose_redraft_fails_cannot_be_accepted(data_dir: Path, engine: Engine):
    # The redraft cites a fact not in the profile: code refuses it, and the answer stays rejected.
    unknown = _result({"1": [{"text": REDRAFTED, "facts": ["F99"]}]})
    runner = AgentRunner(FakeBackend([unknown]))
    watch = Watch(http=httpx2.Client(), runner=runner, ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    application_id, [_, project] = _drafted(engine)
    url = f"/api/applications/{application_id}/draft/{project}"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        failed = client.post(url, json={"decision": "reject", "reason": REASON})
        accepted = client.post(url, json={"decision": "accept"})
        edited = client.post(url, json={"decision": "edit", "text": FORECAST})

    assert (failed.status_code, accepted.status_code, edited.status_code) == (502, 409, 200)
    assert _answer(engine, project).status == "edited"


def test_a_rejected_answers_label_keeps_its_id_reason_and_rejected_text(
    engine: Engine, client: TestClient
):
    application_id, [_, project] = _drafted(engine)

    rejected = client.post(f"/api/applications/{application_id}/draft/{project}",
                           json={"decision": "reject", "reason": REASON})  # fmt: skip

    assert rejected.status_code == 200
    [label] = _labels(engine)
    assert (label.answer_id, label.note, label.rejected_text) == (project, REASON, SIX_YEARS)
    assert _answer(engine, project).text == REDRAFTED


def test_the_trace_shows_the_rejected_text_next_to_its_reason(engine: Engine, client: TestClient):
    application_id, [why, project] = _drafted(engine)
    url = f"/api/applications/{application_id}"
    client.post(f"{url}/draft/{why}", json={"decision": "accept"})
    client.post(f"{url}/draft/{project}", json={"decision": "reject", "reason": REASON})
    client.post(f"{url}/draft/{project}", json={"decision": "accept"})
    assert client.post(f"{url}/answers-checked").status_code == 204

    steps = client.get(f"{url}/trace").json()["steps"]

    [gate] = [s for s in steps if s.get("to_state") == "answers_checked"]
    assert gate["rejections"] == [{"answer_id": project, "reason": REASON, "text": SIX_YEARS}]


def test_an_edited_answers_label_names_its_answer_and_keeps_the_diff(
    engine: Engine, client: TestClient
):
    application_id, [why, _] = _drafted(engine)

    edited = client.post(f"/api/applications/{application_id}/draft/{why}",
                         json={"decision": "edit", "text": f"{SIX_YEARS} Toujours."})  # fmt: skip

    assert edited.status_code == 200
    [label] = _labels(engine)
    assert (label.answer_id, label.rejected_text) == (why, None)
    assert label.diff == [{"op": "equal", "text": SIX_YEARS}, {"op": "insert", "text": "Toujours."}]


def test_a_failed_redraft_keeps_one_label_with_the_rejected_text_and_a_retry_adds_none(
    data_dir: Path, engine: Engine
):
    unknown = _result({"1": [{"text": REDRAFTED, "facts": ["F99"]}]})
    backend = FakeBackend([unknown, REDRAFT])
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    application_id, [_, project] = _drafted(engine)
    url = f"/api/applications/{application_id}"
    answer, again = f"{url}/draft/{project}", "Parle des 120 entrepôts."

    with TestClient(app, base_url="http://127.0.0.1") as client:
        failed = client.post(answer, json={"decision": "reject", "reason": REASON})
        after_failure = (_answer(engine, project).status, _labels(engine))
        trace = client.get(f"{url}/trace").json()
        retried = client.post(answer, json={"decision": "reject", "reason": again})

    assert failed.status_code == 502 and "F99" in failed.json()["detail"]
    status, [label] = after_failure
    assert (status, label.answer_id, label.rejected_text) == ("rejected", project, SIX_YEARS)
    drafting = [s for s in trace["steps"] if s.get("agent") == "drafting"]
    assert drafting[-1]["outcome"] == "invalid_citation"
    assert retried.status_code == 200
    [label] = _labels(engine)
    assert (label.answer_id, label.note, label.rejected_text) == (project, again, SIX_YEARS)
    assert again in backend.specs[1].input  # the retry's drafting, with the new reason
    redrafted = _answer(engine, project)
    assert (redrafted.status, redrafted.text) == ("pending", REDRAFTED)


def test_accepting_an_edited_answer_keeps_the_edit_and_its_one_correction_label(
    engine: Engine, client: TestClient
):
    application_id, [why, _] = _drafted(engine)
    url = f"/api/applications/{application_id}/draft/{why}"
    client.post(url, json={"decision": "edit", "text": "Data engineer."})

    accepted = client.post(url, json={"decision": "accept"})

    assert accepted.status_code == 200
    body = accepted.json()
    assert (body["status"], body["edited_text"]) == ("edited", "Data engineer.")
    answer = _answer(engine, why)
    assert (answer.status, answer.edited_text) == ("edited", "Data engineer.")
    [label] = _labels(engine)  # the edit's, still a correction; the accept adds none
    assert (label.decision, label.correction) == ("edited", True)


def test_the_fill_plan_after_answers_checked_uses_the_edited_text_of_an_accepted_edit(
    data_dir: Path, engine: Engine, client: TestClient
):
    application_id, [why, project] = _drafted(engine)
    url = f"/api/applications/{application_id}"
    client.post(f"{url}/draft/{why}", json={"decision": "edit", "text": "Data engineer."})
    client.post(f"{url}/draft/{why}", json={"decision": "accept"})
    client.post(f"{url}/draft/{project}", json={"decision": "accept"})
    assert client.post(f"{url}/answers-checked").status_code == 204

    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id,
              load_profile(data_dir))  # fmt: skip

    with Session(engine) as session:
        plan = session.get_one(Application, application_id).fill_plan or []
    assert {a["field"]: a["value"] for a in plan} == {0: "Data engineer.", 1: SIX_YEARS}


def test_answers_checked_moves_drafted_once_every_answer_is_accepted_or_edited(
    engine: Engine, client: TestClient
):
    application_id, [why, project] = _drafted(engine)
    empty, _ = _drafted(engine, [])
    url = f"/api/applications/{application_id}"
    client.post(f"{url}/draft/{why}", json={"decision": "accept"})

    early = client.post(f"{url}/answers-checked")
    client.post(f"{url}/draft/{project}", json={"decision": "edit", "text": FORECAST})
    checked = client.post(f"{url}/answers-checked")

    assert (early.status_code, checked.status_code) == (409, 204)
    with Session(engine) as session:
        assert session.get_one(Application, application_id).state == "answers_checked"
        change = session.scalars(select(StateChange).order_by(StateChange.id.desc())).first()
    assert change is not None
    assert (change.from_state, change.to_state, change.actor) == (
        "drafted", "answers_checked", "candidate",
    )  # fmt: skip
    assert client.post(f"/api/applications/{empty}/answers-checked").status_code == 204
    assert client.post(f"{url}/answers-checked").status_code == 409  # no longer drafted


NO_START = "Les faits ne disent pas quand je peux commencer."
START = "Je peux commencer le 4 janvier."


def test_the_gate_refuses_a_missing_answer_until_the_candidate_writes_its_text(
    engine: Engine, client: TestClient
):
    application_id, [why, project] = _drafted(engine)
    with Session(engine) as session, session.begin():  # as Drafting stores a missing answer
        answer = session.get_one(DraftAnswer, project)
        answer.sentences, answer.text, answer.status, answer.missing = [], "", "missing", NO_START
    url = f"/api/applications/{application_id}"
    client.post(f"{url}/draft/{why}", json={"decision": "accept"})

    shown = client.get(f"{url}/draft").json()["answers"][1]
    accepted = client.post(f"{url}/draft/{project}", json={"decision": "accept"})
    early = client.post(f"{url}/answers-checked")
    state = _application_state(engine, application_id)
    written = client.post(f"{url}/draft/{project}", json={"decision": "edit", "text": START})
    checked = client.post(f"{url}/answers-checked")

    assert (shown["status"], shown["missing"], shown["text"]) == ("missing", NO_START, "")
    assert (accepted.status_code, early.status_code, state) == (409, 409, "drafted")
    assert written.status_code == 200
    assert (written.json()["status"], written.json()["edited_text"]) == ("edited", START)
    assert checked.status_code == 204
    assert _application_state(engine, application_id) == "answers_checked"


def _missing(engine: Engine, answer_id: int) -> None:
    with Session(engine) as session, session.begin():  # as Drafting stores a missing answer
        answer = session.get_one(DraftAnswer, answer_id)
        answer.sentences, answer.text, answer.status, answer.missing = [], "", "missing", NO_START


def test_a_missing_answer_on_an_optional_field_is_left_blank_and_the_gate_closes(
    engine: Engine, client: TestClient
):
    fields = [FIELDS[0], {**FIELDS[1], "required": False}]
    application_id, [why, project] = _drafted(engine, fields)
    _missing(engine, project)
    url = f"/api/applications/{application_id}"
    client.post(f"{url}/draft/{why}", json={"decision": "accept"})

    early = client.post(f"{url}/answers-checked")
    offered = client.get(f"{url}/draft").json()["answers"][1]
    cleared = client.post(f"{url}/draft/{project}", json={"decision": "clear"})
    again = client.post(f"{url}/draft/{project}", json={"decision": "clear"})  # a retry
    shown = client.get(f"{url}/draft").json()
    checked = client.post(f"{url}/answers-checked")

    assert early.status_code == 409
    assert (offered["status"], offered["optional"]) == ("missing", True)
    assert (cleared.status_code, cleared.json()["status"]) == (200, "cleared")
    assert (again.status_code, again.json()["status"]) == (200, "cleared")
    assert (shown["answers"][1]["text"], shown["resolved"]) == ("", True)
    assert checked.status_code == 204
    assert _application_state(engine, application_id) == "answers_checked"
    [*_, label] = _labels(engine)  # one label, not a correction: the agent had nothing to write
    assert (label.answer_id, label.decision, label.correction) == (project, "cleared", False)
    assert [x.decision for x in _labels(engine)].count("cleared") == 1


def test_a_missing_answer_on_a_required_field_cannot_be_left_blank(
    engine: Engine, client: TestClient
):
    application_id, [why, project] = _drafted(engine)
    _missing(engine, project)
    url = f"/api/applications/{application_id}"
    client.post(f"{url}/draft/{why}", json={"decision": "accept"})

    offered = client.get(f"{url}/draft").json()["answers"][1]
    cleared = client.post(f"{url}/draft/{project}", json={"decision": "clear"})
    early = client.post(f"{url}/answers-checked")

    assert (offered["status"], offered["optional"]) == ("missing", False)
    assert (cleared.status_code, early.status_code) == (409, 409)
    assert _answer(engine, project).status == "missing"
    assert "cleared" not in [label.decision for label in _labels(engine)]
    assert _application_state(engine, application_id) == "drafted"


@pytest.mark.parametrize("backend", [FakeBackend([AgentResult(
    output={"answers": {"1": {"missing": NO_START}}},
    usage=Usage(model=DRAFTING_MODEL, duration_ms=9000, input_tokens=4000, output_tokens=60),
)])])  # fmt: skip
def test_a_rejected_answer_no_fact_answers_comes_back_missing_for_the_candidate_to_write(
    engine: Engine, client: TestClient, backend: FakeBackend
):
    application_id, [_, project] = _drafted(engine)
    url = f"/api/applications/{application_id}/draft/{project}"

    rejected = client.post(url, json={"decision": "reject", "reason": REASON})

    assert rejected.status_code == 200
    assert (rejected.json()["status"], rejected.json()["missing"]) == ("missing", NO_START)
    answer = _answer(engine, project)
    assert (answer.status, answer.text, answer.sentences) == ("missing", "", [])
    assert [spec.name for spec in backend.specs] == ["drafting"]  # nothing to judge
    assert client.post(url, json={"decision": "accept"}).status_code == 409


def _application_state(engine: Engine, application_id: int) -> str:
    with Session(engine) as session:
        return session.get_one(Application, application_id).state


LETTER_FIELDS: list[dict[str, Any]] = [
    {"label": WHY, "type": "textarea", "required": True, "options": []},
    {"label": "Lettre de motivation", "type": "textarea", "required": False, "options": []},
]


def _letter_result(paragraphs: list[list[dict[str, Any]]]) -> AgentResult:
    usage = Usage(model=DRAFTING_MODEL, duration_ms=9000, input_tokens=4000, output_tokens=600)
    return AgentResult(
        output={"answers": {}, "formal": False, "cover_letter": paragraphs}, usage=usage
    )


def _drafted_with_letter(engine: Engine) -> tuple[int, int, int]:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer", company="Pivoine Analytics",
                      description="Poste en français chez Pivoine Analytics.",
                      state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state="form_captured",
                                  form_fields=LETTER_FIELDS)  # fmt: skip
        session.add(application)
        session.flush()
        application_id = application.id
    initial = AgentResult(
        output={
            "answers": {"0": [{"text": SIX_YEARS, "facts": ["F1"]}]},
            "formal": False,
            "cover_letter": padded(
                [
                    [{"text": SIX_YEARS, "facts": ["F1"]}],
                    [{"text": FORECAST, "facts": ["F3"]}],
                    [{"text": REDRAFTED, "facts": ["F3"]}],
                ]
            ),
        },
        usage=Usage(model=DRAFTING_MODEL, duration_ms=9000, input_tokens=4000, output_tokens=600),
    )
    rows = draft_application(
        AgentRunner(FakeBackend([initial])), engine, application_id, load_profile(DEMO_DIR)
    )
    return application_id, rows[0].id, rows[1].id


def test_short_route_replaces_cover_letter_within_200_words_and_keeps_greeting_and_sign_off(
    data_dir: Path, engine: Engine
):
    short_paragraphs = padded([
        [{"text": "Votre équipe m'intéresse.", "facts": ["F1"]}],
        [{"text": FORECAST, "facts": ["F3"]}],
        [{"text": "Rencontrons-nous.", "facts": ["F1"]}],
    ], 175)  # fmt: skip
    backend = FakeBackend([_letter_result(short_paragraphs)])
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    application_id, question_id, letter_id = _drafted_with_letter(engine)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert (
            client.post(
                f"/api/applications/{application_id}/draft/{letter_id}", json={"decision": "accept"}
            ).status_code
            == 200
        )
        res = client.post(f"/api/applications/{application_id}/draft/{letter_id}/short")
        not_letter = client.post(f"/api/applications/{application_id}/draft/{question_id}/short")

    assert res.status_code == 200
    assert not_letter.status_code == 409
    body = res.json()
    assert body["status"] == "pending"
    assert body["edited_text"] is None
    assert body["text"].startswith("Madame, Monsieur,\n\n")
    assert "\n\nCordialement,\n" in body["text"]
    assert "Votre équipe m'intéresse." in body["text"]
    assert '"short"' in backend.specs[0].input
    saved = _answer(engine, letter_id)
    assert saved.status == "pending" and saved.text == body["text"]
    label = _labels(engine)[-1]
    assert (label.level, label.decision, label.correction, label.note) == (
        "answers", "rejected", True, "short",
    )  # fmt: skip


def test_the_short_letters_label_keeps_the_long_letters_text(data_dir: Path, engine: Engine):
    short = padded([[{"text": t, "facts": ["F1"]}] for t in ("Bonjour.", SIX_YEARS, "Merci.")], 175)
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(FakeBackend([_letter_result(short)])),
                  ms_client_id=None)  # fmt: skip
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    application_id, _, letter_id = _drafted_with_letter(engine)
    long_letter = _answer(engine, letter_id).text

    with TestClient(app, base_url="http://127.0.0.1") as client:
        res = client.post(f"/api/applications/{application_id}/draft/{letter_id}/short")

    assert res.status_code == 200 and res.json()["text"] != long_letter
    [label] = _labels(engine)
    assert (label.note, label.answer_id, label.rejected_text) == ("short", letter_id, long_letter)


@pytest.mark.parametrize(
    ("words", "paragraphs", "problem"),
    [(74, 3, "222 words, not 135 to 220"), (44, 3, "132 words, not 135 to 220"),
     (88, 2, "2 paragraphs, not 3")],
    ids=["222-words", "132-words", "2-paragraphs"],
)  # fmt: skip
def test_a_short_letter_not_in_3_paragraphs_of_150_to_200_words_give_or_take_10_percent_is_refused(
    data_dir: Path, engine: Engine, words: int, paragraphs: int, problem: str
):
    refused = [[{"text": " ".join(["mot"] * words), "facts": ["F1"]}]] * paragraphs
    short = padded([[{"text": "Bonjour.", "facts": ["F1"]}]] * 3, 175)
    backend = FakeBackend([_letter_result(refused), _letter_result(short), _supported(3)])
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    application_id, _, letter_id = _drafted_with_letter(engine)
    before = _answer(engine, letter_id)
    url = f"/api/applications/{application_id}/draft/{letter_id}/short"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        res = client.post(url)
        after = _answer(engine, letter_id)
        retried = client.post(url)

    assert res.status_code == 502
    assert res.json()["detail"] == f"Drafting refused: the cover letter has {problem}."
    assert (after.text, after.status, after.edited_text) == (
        before.text, before.status, before.edited_text,
    )  # fmt: skip
    with Session(engine) as session:
        outcomes = session.scalars(select(AgentRun.outcome).where(AgentRun.agent == "drafting"))
        assert list(outcomes)[-2:] == ["letter_structure", "ok"]
    assert retried.status_code == 200 and [label.note for label in _labels(engine)] == ["short"]


@contextmanager
def _client_with(data_dir: Path, backend: FakeBackend | None) -> Generator[TestClient]:
    watch = (
        Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
        if backend is not None
        else None
    )
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _supported(count: int = 1) -> AgentResult:
    usage = Usage(model=JUDGE_MODEL, duration_ms=1000, input_tokens=500, output_tokens=50)
    verdicts = [{"supported": True, "reason": None}] * count
    return AgentResult(output={"verdicts": verdicts}, usage=usage)


def test_two_remarks_on_answer_1_draft_only_answer_1_once_with_both_remarks_and_instruction(
    data_dir: Path, engine: Engine
):
    app_id, [first, second] = _drafted(engine)
    backend = FakeBackend([_result({"0": [{"text": FORECAST, "facts": ["F3"]}]}), _supported()])
    payload = {
        "remarks": [
            {"answer_id": first, "passage": "data engineer", "text": "trop vague"},
            {"answer_id": first, "passage": "six ans", "text": "précise les entreprises"},
        ],
        "instruction": "ton plus direct",
    }

    with _client_with(data_dir, backend) as client:
        res = client.post(f"/api/applications/{app_id}/rewrite", json=payload)

    assert res.status_code == 200
    [spec] = [s for s in backend.specs if s.name == "drafting"]
    sent = json.loads(spec.input)
    assert sent["questions"] == [{"field": 0, "label": WHY}]
    assert sent["rejected"]["instruction"] == "ton plus direct"
    assert sent["rejected"]["remarks"] == [
        {"passage": "data engineer", "text": "trop vague"},
        {"passage": "six ans", "text": "précise les entreprises"},
    ]
    assert (_answer(engine, first).text, _answer(engine, second).text) == (FORECAST, SIX_YEARS)


@pytest.mark.parametrize(
    "passage", ["absent du texte", "(#F1)", "   "], ids=["missing", "fact", "blank"]
)
def test_remark_whose_passage_is_not_in_text_is_refused_422_and_nothing_is_drafted(
    data_dir: Path, engine: Engine, passage: str
):
    app_id, [first, second] = _drafted(engine)
    backend = FakeBackend([])
    payload = {
        "remarks": [
            {"answer_id": first, "passage": "six ans", "text": "trop vague"},
            {"answer_id": second, "passage": passage, "text": "je n'ai jamais dit ça"},
        ],
        "instruction": "ton plus direct",
    }

    with _client_with(data_dir, backend) as client:
        res = client.post(f"/api/applications/{app_id}/rewrite", json=payload)

    assert res.status_code == 422 and (backend.specs, _labels(engine)) == ([], [])
    assert (_answer(engine, first).text, _answer(engine, second).text) == (SIX_YEARS, SIX_YEARS)


def test_each_remark_is_stored_as_answers_correction_label_with_passage_text_and_keep(
    data_dir: Path, engine: Engine
):
    app_id, [first, _] = _drafted(engine)
    backend = FakeBackend([_result({"0": [{"text": FORECAST, "facts": ["F3"]}]}), _supported()])
    payload = {"remarks": [
        {"answer_id": first, "passage": "data engineer", "text": "trop vague"},
        {"answer_id": first, "passage": "six ans", "text": "je n'ai jamais dit ça", "keep": False},
    ]}  # fmt: skip

    with _client_with(data_dir, backend) as client:
        res = client.post(f"/api/applications/{app_id}/rewrite", json=payload)
        control = client.get("/api/control").json()

    assert res.status_code == 200
    assert [
        (x.level, x.correction, x.answer_id, x.passage, x.note, x.keep) for x in _labels(engine)
    ] == [
        ("answers", True, first, "data engineer", "trop vague", True),
        ("answers", True, first, "six ans", "je n'ai jamais dit ça", False),
    ]
    rate = next(lvl for lvl in control["levels"] if lvl["level"] == "answers")
    assert (rate["labels"], rate["corrections"]) == (2, 2)


def test_failed_rewrite_keeps_previous_text_shows_error_and_retry_drafts_it_once(
    data_dir: Path, engine: Engine
):
    app_id, [first, second] = _drafted(engine)
    ok_first = _result({"0": [{"text": FORECAST, "facts": ["F3"]}]})
    bad_second = _result({"1": [{"text": REDRAFTED, "facts": ["F99"]}]})
    backend = FakeBackend([ok_first, _supported(), bad_second, REDRAFT, _supported()])
    payload = {
        "remarks": [
            {"answer_id": first, "passage": "six ans", "text": "trop vague"},
            {"answer_id": second, "passage": "data engineer", "text": "parle du projet"},
        ],
        "instruction": "ton plus direct",
    }

    with _client_with(data_dir, backend) as client:
        failed = client.post(f"/api/applications/{app_id}/rewrite", json=payload)
        draft_fail = client.get(f"/api/applications/{app_id}/draft").json()
        board_fail = client.get("/api/applications").json()["waiting"][0]
        second_after_fail = _answer(engine, second).text
        retried = client.post(f"/api/applications/{app_id}/rewrite", json=payload)

    assert failed.status_code == 502 and "F99" in failed.json()["detail"]
    assert draft_fail["draft_error"] and "F99" in draft_fail["draft_error"]
    assert (board_fail["draft_error"], second_after_fail) == (draft_fail["draft_error"], SIX_YEARS)
    assert retried.status_code == 200 and retried.json()["draft_error"] is None
    assert (_answer(engine, first).text, _answer(engine, second).text) == (FORECAST, REDRAFTED)
    fields = [
        json.loads(s.input)["rejected"]["field"] for s in backend.specs if s.name == "drafting"
    ]
    assert (fields, len(_labels(engine))) == ([0, 1, 1], 2)
    with Session(engine) as session:
        q = select(AgentRun.outcome).where(AgentRun.agent == "drafting").order_by(AgentRun.id)
        assert list(session.scalars(q)) == ["ok", "ok", "invalid_citation", "ok"]


def test_agent_error_on_edited_answer_keeps_previous_version_and_retry_succeeds_once(
    data_dir: Path, engine: Engine
):
    app_id, [first, _] = _drafted(engine)
    edited = "Six ans de data engineering chez Brindille Logistique."
    err = AgentError("drafting", FailureKind.UNKNOWN, "code 1")
    ok = _result({"0": [{"text": FORECAST, "facts": ["F3"]}]})
    backend = FakeBackend([err, ok, _supported()])
    payload = {"remarks": [{"answer_id": first, "passage": "Brindille", "text": "trop long"}]}

    with _client_with(data_dir, backend) as client:
        edit = client.post(f"/api/applications/{app_id}/draft/{first}",
                           json={"decision": "edit", "text": edited})  # fmt: skip
        failed = client.post(f"/api/applications/{app_id}/rewrite", json=payload)
        after_fail = (_answer(engine, first).status, _answer(engine, first).edited_text)
        retried = client.post(f"/api/applications/{app_id}/rewrite", json=payload)

    assert (edit.status_code, failed.status_code) == (200, 502) and after_fail == ("edited", edited)
    assert retried.status_code == 200 and retried.json()["draft_error"] is None
    saved = _answer(engine, first)
    assert (saved.status, saved.text, saved.edited_text) == ("pending", FORECAST, None)
    assert len([x for x in _labels(engine) if x.decision == "remark"]) == 1


def test_instruction_alone_rewrites_every_text_including_cover_letter(
    data_dir: Path, engine: Engine
):
    app_id, q_id, letter_id = _drafted_with_letter(engine)
    letter = _letter_result(padded([[{"text": FORECAST, "facts": ["F3"]}],
                                    [{"text": REDRAFTED, "facts": ["F3"]}],
                                    [{"text": SIX_YEARS, "facts": ["F1"]}]]))  # fmt: skip
    backend = FakeBackend([_result({"0": [{"text": FORECAST, "facts": ["F3"]}]}), _supported(),
                           letter, _supported(3)])  # fmt: skip

    with _client_with(data_dir, backend) as client:
        res = client.post(f"/api/applications/{app_id}/rewrite",
                          json={"instruction": "ton plus direct"})  # fmt: skip

    assert res.status_code == 200
    drafting = [s for s in backend.specs if s.name == "drafting"]
    assert len(drafting) == 2
    assert all(
        json.loads(s.input)["rejected"]["instruction"] == "ton plus direct" for s in drafting
    )
    assert _answer(engine, q_id).text == FORECAST
    assert _answer(engine, letter_id).text.startswith(f"Madame, Monsieur,\n\n{FORECAST}")


def test_rewrite_refuses_empty_body_unknown_ids_wrong_state_watch_off_and_concurrent(
    data_dir: Path, engine: Engine
):
    app_id, [first, second] = _drafted(engine)
    hold = threading.Event()
    ok = _result({"0": [{"text": FORECAST, "facts": ["F3"]}]})
    backend = FakeBackend([ok, _supported()], hold)
    url = f"/api/applications/{app_id}/rewrite"
    remark = {"remarks": [{"answer_id": first, "passage": "six ans", "text": "vague"}]}

    with _client_with(data_dir, None) as no_watch:
        assert no_watch.post(url, json={"instruction": "ton plus direct"}).status_code == 503

    with _client_with(data_dir, backend) as client:
        bad_app = client.post("/api/applications/999/rewrite", json={"instruction": "x"})
        missing = {"remarks": [{"answer_id": 999, "passage": "x", "text": "y"}]}
        codes = (
            client.post(url, json={}).status_code,
            bad_app.status_code,
            client.post(url, json=missing).status_code,
        )
        assert codes == (422, 404, 404)
        with ThreadPoolExecutor() as pool:
            running = pool.submit(client.post, url, json=remark)
            try:
                assert backend.started.wait(10)
                duplicate = pool.submit(client.post, url, json=remark).result(10)
            finally:
                hold.set()
            assert (running.result(10).status_code, duplicate.status_code) == (200, 409)
        for aid in (first, second):
            client.post(f"/api/applications/{app_id}/draft/{aid}", json={"decision": "accept"})
        assert client.post(f"/api/applications/{app_id}/answers-checked").status_code == 204
        assert client.post(url, json={"instruction": "ton plus direct"}).status_code == 409


def _form_captured(engine: Engine, company: str = "Brindille Logistique") -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer", company=company, state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        app = Application(user_id=1, offer_id=offer.id, state="form_captured", form_fields=FIELDS)
        session.add(app)
        session.flush()
        return app.id


def test_rewrite_with_kept_and_unkept_remarks_creates_one_writing_rule(
    data_dir: Path, engine: Engine
):
    app_id, [first, _] = _drafted(engine)
    backend = FakeBackend([_result({"0": [{"text": FORECAST, "facts": ["F3"]}]}), _supported()])
    payload = {"remarks": [
        {"answer_id": first, "passage": "data engineer", "text": "jamais cette formule"},
        {"answer_id": first, "passage": "six ans", "text": "trop court", "keep": False},
    ]}  # fmt: skip

    with _client_with(data_dir, backend) as client:
        res = client.post(f"/api/applications/{app_id}/rewrite", json=payload)
        rules = client.get("/api/writing-rules")

    assert (res.status_code, rules.status_code) == (200, 200)
    [rule] = rules.json()
    assert (rule["passage"], rule["text"], rule["application_id"], rule["company"]) == (
        "data engineer", "jamais cette formule", app_id, "Pivoine Analytics",
    )  # fmt: skip
    assert rule["title"] == "Data engineer" and rule["created_at"].endswith("Z")


def test_next_first_draft_and_rewrite_of_another_application_send_writing_rules(
    data_dir: Path, engine: Engine
):
    app1, [first, _] = _drafted(engine)
    ok = _result({"0": [{"text": FORECAST, "facts": ["F3"]}]})
    with _client_with(data_dir, FakeBackend([ok, _supported()])) as client:
        r = client.post(f"/api/applications/{app1}/rewrite", json={"remarks": [
            {"answer_id": first, "passage": "data engineer", "text": "jamais cette formule"},
        ]})  # fmt: skip
        assert r.status_code == 200

    app2 = _form_captured(engine)
    draft_backend = FakeBackend([DRAFTED, _supported(2)])
    draft_application(AgentRunner(draft_backend), engine, app2, load_profile(DEMO_DIR))
    expected = [{"passage": "data engineer", "text": "jamais cette formule"}]
    spec = next(s for s in draft_backend.specs if s.name == "drafting")
    assert json.loads(spec.input)["writing_rules"] == expected
    assert "writing_rules" in SYSTEM_PROMPT and "fact" in SYSTEM_PROMPT.lower()

    again_b = FakeBackend([ok, _supported(), REDRAFT, _supported()])
    with _client_with(data_dir, again_b) as client:
        assert client.post(f"/api/applications/{app2}/rewrite",
                           json={"instruction": "ton plus direct"}).status_code == 200  # fmt: skip
    rewrite_spec = next(s for s in again_b.specs if s.name == "drafting")
    assert json.loads(rewrite_spec.input)["writing_rules"] == expected


def test_edited_rule_sends_new_text_and_deleted_rule_is_no_longer_sent(
    data_dir: Path, engine: Engine
):
    app1, [first, _] = _drafted(engine)
    ok = _result({"0": [{"text": FORECAST, "facts": ["F3"]}]})
    with _client_with(data_dir, FakeBackend([ok, _supported()])) as client:
        client.post(f"/api/applications/{app1}/rewrite", json={"remarks": [
            {"answer_id": first, "passage": "data engineer", "text": "formule creuse"},
            {"answer_id": first, "passage": "six ans", "text": "donne des exemples"},
        ]})  # fmt: skip
        listed = client.get("/api/writing-rules").json()
        assert [r["passage"] for r in listed] == ["six ans", "data engineer"]
        first_id, second_id = listed[1]["id"], listed[0]["id"]

        ed = client.patch(f"/api/writing-rules/{first_id}", json={"text": "jamais cette formule"})
        assert ed.status_code == 200 and ed.json()["text"] == "jamais cette formule"

        b2 = FakeBackend([DRAFTED, _supported(2)])
        draft_application(AgentRunner(b2), engine, _form_captured(engine), load_profile(DEMO_DIR))
        sent2 = json.loads(next(s for s in b2.specs if s.name == "drafting").input)["writing_rules"]
        assert sent2 == [
            {"passage": "data engineer", "text": "jamais cette formule"},
            {"passage": "six ans", "text": "donne des exemples"},
        ]

        assert client.delete(f"/api/writing-rules/{first_id}").status_code == 204
        b3 = FakeBackend([DRAFTED, _supported(2)])
        draft_application(AgentRunner(b3), engine, _form_captured(engine), load_profile(DEMO_DIR))
        sent3 = json.loads(next(s for s in b3.specs if s.name == "drafting").input)["writing_rules"]
        assert sent3 == [{"passage": "six ans", "text": "donne des exemples"}]

        assert client.delete(f"/api/writing-rules/{second_id}").status_code == 204
        b4 = FakeBackend([DRAFTED, _supported(2)])
        draft_application(AgentRunner(b4), engine, _form_captured(engine), load_profile(DEMO_DIR))
        assert "writing_rules" not in json.loads(
            next(s for s in b4.specs if s.name == "drafting").input
        )


def test_failed_rewrite_keeps_rules_and_retry_creates_no_duplicate(data_dir: Path, engine: Engine):
    app_id, [first, _] = _drafted(engine)
    err = AgentError("drafting", FailureKind.UNKNOWN, "code 1")
    bad = _result({"0": [{"text": FORECAST, "facts": ["F99"]}]})
    ok = _result({"0": [{"text": FORECAST, "facts": ["F3"]}]})
    payload = {"remarks": [
        {"answer_id": first, "passage": "data engineer", "text": "jamais cette formule"},
        {"answer_id": first, "passage": "six ans", "text": "trop court", "keep": False},
    ]}  # fmt: skip

    with _client_with(data_dir, FakeBackend([err, bad, ok, _supported()])) as client:
        inv = client.post(f"/api/applications/{app_id}/rewrite", json={"remarks": [
            {"answer_id": first, "passage": "absent", "text": "nope"},
        ]})  # fmt: skip
        assert inv.status_code == 422 and client.get("/api/writing-rules").json() == []
        f1 = client.post(f"/api/applications/{app_id}/rewrite", json=payload)
        after1 = client.get("/api/writing-rules").json()
        draft1 = client.get(f"/api/applications/{app_id}/draft").json()
        f2 = client.post(f"/api/applications/{app_id}/rewrite", json=payload)
        after2 = client.get("/api/writing-rules").json()
        res = client.post(f"/api/applications/{app_id}/rewrite", json=payload)
        after3 = client.get("/api/writing-rules").json()

    assert (f1.status_code, f2.status_code, res.status_code) == (502, 502, 200)
    assert draft1["draft_error"] and res.json()["draft_error"] is None
    assert len(after1) == len(after2) == len(after3) == 1
    assert (after3[0]["passage"], after3[0]["text"]) == ("data engineer", "jamais cette formule")


CORDIALEMENT = "Écrire « Cordialement, » quand l'offre tutoie."


def _rules_in_db(engine: Engine) -> list[tuple[int | None, str, str]]:
    with Session(engine) as session:
        rows = session.scalars(select(WritingRule).order_by(WritingRule.id))
        return [(rule.application_id, rule.passage, rule.text) for rule in rows]


def test_post_creates_a_general_rule_and_refuses_a_blank_or_too_long_text(
    engine: Engine, client: TestClient
):
    refused = (
        client.post("/api/writing-rules", json={"text": "   "}).status_code,
        client.post("/api/writing-rules", json={"text": "x" * 2001}).status_code,
        client.post("/api/writing-rules", json={}).status_code,
    )
    assert refused == (422, 422, 422) and _rules_in_db(engine) == []

    created = client.post("/api/writing-rules", json={"text": f"  {CORDIALEMENT} "})

    assert created.status_code == 201
    body = created.json()
    assert (body["text"], body["passage"], body["application_id"]) == (CORDIALEMENT, "", None)
    assert (body["title"], body["company"]) == (None, None)
    assert _rules_in_db(engine) == [(None, "", CORDIALEMENT)]


def _rule_from_remark(data_dir: Path, engine: Engine) -> int:
    """A rule kept from a remark on a drafted Pivoine Analytics application: its application."""
    app_id, [first, _] = _drafted(engine)
    ok = _result({"0": [{"text": FORECAST, "facts": ["F3"]}]})
    with _client_with(data_dir, FakeBackend([ok, _supported()])) as client:
        assert client.post(f"/api/applications/{app_id}/rewrite", json={"remarks": [
            {"answer_id": first, "passage": "data engineer", "text": "jamais cette formule"},
        ]}).status_code == 200  # fmt: skip
    return app_id


def test_general_rule_is_listed_beside_a_rule_from_a_remark(
    data_dir: Path, engine: Engine, client: TestClient
):
    app_id = _rule_from_remark(data_dir, engine)
    assert client.post("/api/writing-rules", json={"text": CORDIALEMENT}).status_code == 201

    general, remark = client.get("/api/writing-rules").json()

    assert (general["text"], general["passage"]) == (CORDIALEMENT, "")
    assert (general["application_id"], general["title"], general["company"]) == (None, None, None)
    assert (remark["application_id"], remark["company"]) == (app_id, "Pivoine Analytics")


def test_drafting_receives_the_general_rule_with_the_others_oldest_first(
    data_dir: Path, engine: Engine, client: TestClient
):
    _rule_from_remark(data_dir, engine)
    assert client.post("/api/writing-rules", json={"text": CORDIALEMENT}).status_code == 201

    backend = FakeBackend([DRAFTED, _supported(2)])
    draft_application(AgentRunner(backend), engine, _form_captured(engine), load_profile(DEMO_DIR))

    spec = next(s for s in backend.specs if s.name == "drafting")
    assert json.loads(spec.input)["writing_rules"] == [
        {"passage": "data engineer", "text": "jamais cette formule"},
        {"passage": "", "text": CORDIALEMENT},
    ]
    assert "no passage holds for every text" in " ".join(SYSTEM_PROMPT.split())


def test_patch_then_delete_edit_and_remove_a_general_rule(engine: Engine, client: TestClient):
    rule_id = client.post("/api/writing-rules", json={"text": CORDIALEMENT}).json()["id"]

    edited = client.patch(f"/api/writing-rules/{rule_id}", json={"text": "Partir de la lettre."})

    assert edited.status_code == 200
    body = edited.json()
    assert (body["text"], body["application_id"]) == ("Partir de la lettre.", None)
    assert _rules_in_db(engine) == [(None, "", "Partir de la lettre.")]
    assert client.delete(f"/api/writing-rules/{rule_id}").status_code == 204
    assert _rules_in_db(engine) == [] and client.get("/api/writing-rules").json() == []


def test_writing_rules_api_refuses_unknown_ids_and_blank_edit(data_dir: Path, engine: Engine):
    app_id, [first, _] = _drafted(engine)
    ok = _result({"0": [{"text": FORECAST, "facts": ["F3"]}]})
    with _client_with(data_dir, FakeBackend([ok, _supported()])) as client:
        client.post(f"/api/applications/{app_id}/rewrite", json={"remarks": [
            {"answer_id": first, "passage": "data engineer", "text": "jamais cette formule"},
        ]})  # fmt: skip
        rule_id = client.get("/api/writing-rules").json()[0]["id"]
        codes = (
            client.patch("/api/writing-rules/999", json={"text": "x"}).status_code,
            client.delete("/api/writing-rules/999").status_code,
            client.patch(f"/api/writing-rules/{rule_id}", json={"text": "   "}).status_code,
        )
        assert codes == (404, 404, 422)
        assert client.get("/api/writing-rules").json()[0]["text"] == "jamais cette formule"
        ed = client.patch(f"/api/writing-rules/{rule_id}", json={"text": "style direct"})
        assert ed.status_code == 200
        assert client.delete(f"/api/writing-rules/{rule_id}").status_code == 204
        assert client.delete(f"/api/writing-rules/{rule_id}").status_code == 404
