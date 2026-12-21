"""On copilot, a question the candidate points at is drafted for its box in the question's own
words (#1234): the box the extension read as « question_7 » keeps that label for the page, and
Drafting reads the question. In the real app on a real database; the models are mocked."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from answer_rewriting import NOT_JUDGED, Held, redrafted, rewrite_answer, stored_answer
from chrome_reading import Chrome, get_application
from code_filling import (
    ALL_HELD,
    FORM,
    IDENTITY,
    IDENTITY_HELD,
    PLANNED,
    WHEN_TEXT,
    WHY_TEXT,
    agent_names,
    code_fill_client,
    drafted_answers,
    fill_actions,
    planned_application,
    post_form,
    read_field,
    read_locks,
    report_fills,
    start_code_fill,
)
from code_filling import engine as engine  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from workday_pages import post_workday_page, start_workday, workday_answer

from applai.agents import AgentError, AgentResult, FailureKind, FakeBackend, Usage
from applai.models import Application
from applai.orchestrator import Actor, ApplicationState, move

ASKED = read_field("question_7", "textarea")  # labelOf fell back to the box's name
FORM_ASKED = [*PLANNED, ASKED]  # the box is field 7
QUESTION = "Que changeriez-vous en premier chez Northwind ?"
OTHER = "Quel entrepôt de Northwind visiteriez-vous d'abord ?"
WHY_QUESTION = "Pourquoi Northwind, en deux phrases ?"
BLIND = "Je mesure avant de construire."  # drafted from « question_7 » alone
ANSWER = "Je mesurerais d'abord les délais de livraison des 120 entrepôts."
AGAIN = "Je commencerais par la prévision des délais de livraison."
NEW_WHY = "Northwind relie 120 entrepôts : j'en ai prévu les délais de livraison."
OPUS = Usage(model="claude-opus-5-5")
NO_FACT = AgentResult(output={"answers": {"7": {"missing": "No fact says it."}}}, usage=OPUS)


def _drafted() -> list[AgentResult | Exception]:
    """The pipeline's Drafting, answering fields 5, 6 and 7 (blind), then its judge's, failing."""
    texts = [(5, WHY_TEXT), (6, WHEN_TEXT), (7, BLIND)]
    answers = {str(i): [{"text": text, "facts": ["F3"]}] for i, text in texts}
    return [AgentResult(output={"answers": answers}, usage=OPUS), NOT_JUDGED]


def _ask(client: TestClient, aid: int, field: int = 7, label: str = QUESTION, **more: Any) -> Any:
    body = {"field": field, "label": label} | more
    return client.post(f"/api/applications/{aid}/questions", json=body)


def _filled(client: TestClient, engine: Engine) -> int:
    """The form with the box, planned, then filled whole by code; Review runs and fails."""
    aid = planned_application(client, engine, FORM_ASKED)
    assert report_fills(client, aid, ALL_HELD | {7: "held"}).status_code == 204
    assert get_application(engine, aid).state == ApplicationState.FILLED
    return aid


def _drafting_input(backend: FakeBackend) -> dict[str, Any]:
    return json.loads([spec for spec in backend.specs if spec.name == "drafting"][-1].input)


def _field(engine: Engine, aid: int, index: int) -> dict[str, Any]:
    return (get_application(engine, aid).form_fields or [])[index]


def test_a_box_read_as_question_7_is_drafted_in_the_questions_words_and_handed_to_the_page(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*_drafted(), LookupError("review"), *redrafted(7, ANSWER))

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        asked = _ask(client, aid, instruction="Parle des entrepôts")
        fill = post_form(client, aid, FORM_ASKED)

    assert asked.status_code == 200, asked.text
    sent = {"field": 7, "label": QUESTION, "instruction": "Parle des entrepôts"}
    assert _drafting_input(backend)["questions"] == [sent]
    answer = stored_answer(engine, aid, 7)
    assert (answer.label, answer.text, answer.status) == (QUESTION, ANSWER, "accepted")
    named = [(a["label"], a["field_label"]) for a in asked.json()["answers"] if a["text"] == ANSWER]
    assert named == [(QUESTION, "question_7")]  # the panel matches the page on the field's own
    assert (_field(engine, aid, 7)["label"], _field(engine, aid, 7)["question"]) == (
        "question_7",
        QUESTION,
    )
    assert fill_actions(fill) == [(7, "question_7", ANSWER)]


def test_two_boxes_under_one_label_give_each_answer_its_place_among_them(
    tmp_path: Path, engine: Engine
):
    texts = [(5, WHY_TEXT), (6, WHEN_TEXT), (7, BLIND), (8, AGAIN)]
    answers = {str(i): [{"text": text, "facts": ["F3"]}] for i, text in texts}
    blind = AgentResult(output={"answers": answers}, usage=OPUS)
    backend = Chrome(blind, NOT_JUDGED, *redrafted(8, ANSWER))

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, [*FORM_ASKED, ASKED])
        asked = _ask(client, aid, field=8)

    assert asked.status_code == 200, asked.text
    placed = [(a["label"], a["field_label"], a["field_nth"]) for a in asked.json()["answers"]]
    assert placed[-2:] == [("question_7", "question_7", 0), (QUESTION, "question_7", 1)]


def test_the_same_question_posted_again_replaces_its_one_answer_and_the_page_gets_one_action(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(
        *_drafted(), LookupError("review"), *redrafted(7, ANSWER), *redrafted(7, AGAIN)
    )

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        first, second = _ask(client, aid), _ask(client, aid)
        fill = post_form(client, aid, FORM_ASKED)

    assert (first.status_code, second.status_code) == (200, 200)
    assert stored_answer(engine, aid, 7).text == AGAIN  # one row: .one() holds
    assert fill_actions(fill) == [(7, "question_7", AGAIN)]


@pytest.mark.parametrize(
    "failure", [AgentError("drafting", FailureKind.OVERLOADED), NO_FACT], ids=["run", "no_fact"]
)
def test_a_failed_drafting_keeps_the_question_and_answer_hands_nothing_and_its_retry_drafts(
    tmp_path: Path, engine: Engine, failure: AgentResult | Exception
):
    backend = Chrome(
        *_drafted(), LookupError("review"), *redrafted(7, ANSWER), failure, *redrafted(7, AGAIN)
    )

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        assert _ask(client, aid).status_code == 200
        assert fill_actions(post_form(client, aid, FORM_ASKED)) == [(7, "question_7", ANSWER)]
        assert report_fills(client, aid, {7: "held"}).status_code == 204
        failed = _ask(client, aid, label=OTHER)
        kept = (get_application(engine, aid), stored_answer(engine, aid, 7))
        nothing = post_form(client, aid, FORM_ASKED)
        again = _ask(client, aid, label=OTHER)
        fill = post_form(client, aid, FORM_ASKED)

    application, answer = kept
    assert failed.status_code == 502
    assert application.draft_error and (application.form_fields or [])[7]["question"] == QUESTION
    assert (answer.text, answer.label) == (ANSWER, QUESTION)
    assert nothing.json() == {"answer": "done", "actions": []}
    assert again.status_code == 200, again.text
    assert get_application(engine, aid).draft_error is None
    assert (_field(engine, aid, 7)["question"], stored_answer(engine, aid, 7).text) == (
        OTHER,
        AGAIN,
    )
    assert fill_actions(fill) == [(7, "question_7", AGAIN)]


@pytest.mark.parametrize("busy", ["drafting", "planning"])
def test_a_question_while_drafting_runs_or_the_fill_is_planned_is_refused_before_any_run(
    tmp_path: Path, engine: Engine, busy: str
):
    backend = Held(*_drafted(), *redrafted(5, NEW_WHY))

    with code_fill_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = planned_application(client, engine, FORM_ASKED)
        if busy == "drafting":  # a rewrite of field 5 runs
            backend.free.clear()
            running = pool.submit(
                rewrite_answer, client, aid, 5, "120 entrepôts", "nomme Northwind"
            )
            try:
                assert backend.drafting.wait(10)
                refused = _ask(client, aid)
            finally:
                backend.free.set()
            assert running.result(30).status_code == 200
        else:  # answers_checked, no plan and no error: the plan runs
            with Session(engine) as session, session.begin():
                application = session.get_one(Application, aid)
                application.fill_plan = application.fill_fields = None
            refused = _ask(client, aid)

    assert refused.status_code == 409, refused.text
    assert "question" not in _field(engine, aid, 7)
    assert stored_answer(engine, aid, 7).text == BLIND
    assert agent_names(backend).count("drafting") == (2 if busy == "drafting" else 1)


def test_the_question_stays_when_the_loop_reads_its_page_again_and_a_workday_page_joins(
    tmp_path: Path, engine: Engine
):
    page, city = [ASKED], [read_field("Ville", "text")]  # Ville: no question, no Drafting run
    blind = AgentResult(output={"answers": {"4": [{"text": BLIND, "facts": ["F3"]}]}}, usage=OPUS)
    backend = Chrome(blind, NOT_JUDGED, *redrafted(4, ANSWER))

    with code_fill_client(tmp_path, backend) as client:
        aid = start_workday(client)
        assert fill_actions(post_workday_page(client, aid, FORM[:4])) == IDENTITY
        assert report_fills(client, aid, IDENTITY_HELD).status_code == 204
        read_locks(client)
        assert workday_answer(post_workday_page(client, aid, FORM[:4])) == "turn"
        assert workday_answer(post_workday_page(client, aid, page)) == "wait"  # joins: page 2
        assert fill_actions(post_workday_page(client, aid, page)) == [(0, "question_7", BLIND)]
        assert report_fills(client, aid, {0: "held"}).status_code == 204
        asked = _ask(client, aid, field=0)
        again = post_workday_page(client, aid, page)
        assert report_fills(client, aid, {0: "held"}).status_code == 204
        read_locks(client)
        turned = workday_answer(post_workday_page(client, aid, page))
        joined = post_workday_page(client, aid, city)

    assert asked.status_code == 200, asked.text
    assert fill_actions(again) == [(0, "question_7", ANSWER)]
    assert (turned, joined.status_code) == ("turn", 200)
    fields = get_application(engine, aid).form_fields or []
    assert [(f["label"], f["page"]) for f in fields[4:]] == [("question_7", 2), ("Ville", 3)]
    assert fields[4]["question"] == QUESTION


def test_the_fill_planned_again_after_a_fill_error_holds_the_answer_for_its_box(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*_drafted(), *redrafted(7, ANSWER))

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, FORM_ASKED)
        assert _ask(client, aid).status_code == 200
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).fill_error = "fill_not_filled"
        start_code_fill(client)  # « Réessayer »: the click again plans the fill again
        application = get_application(engine, aid)

    assert application.fill_error is None
    action = {"field": 7, "label": "question_7", "kind": "fill", "value": ANSWER}
    assert action in (application.fill_plan or [])


def test_an_answer_drafted_again_after_the_answers_are_reopened_is_asked_the_question(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*_drafted(), *redrafted(7, ANSWER), *redrafted(7, AGAIN))

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, FORM_ASKED)
        assert _ask(client, aid).status_code == 200
        reopened = client.post(f"/api/applications/{aid}/reopen-answers")
        rewrite = rewrite_answer(client, aid, 7, "120 entrepôts", "plus court")

    assert (reopened.status_code, rewrite.status_code) == (204, 200)
    assert _drafting_input(backend)["questions"] == [{"field": 7, "label": QUESTION}]
    assert (stored_answer(engine, aid, 7).text, _field(engine, aid, 7)["question"]) == (
        AGAIN,
        QUESTION,
    )


def test_two_posts_on_two_fields_that_overlap_the_second_is_refused_then_both_answers_are_kept(
    tmp_path: Path, engine: Engine
):
    backend = Held(*_drafted(), *redrafted(7, ANSWER), *redrafted(5, NEW_WHY))

    with code_fill_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = planned_application(client, engine, FORM_ASKED)
        backend.free.clear()
        first = pool.submit(_ask, client, aid)
        try:
            assert backend.drafting.wait(10)
            second = _ask(client, aid, field=5, label=WHY_QUESTION)
        finally:
            backend.free.set()
        done = first.result(30)
        again = _ask(client, aid, field=5, label=WHY_QUESTION)
        fill = fill_actions(post_form(client, aid, FORM_ASKED))

    assert (done.status_code, second.status_code, again.status_code) == (200, 409, 200)
    assert (_field(engine, aid, 7)["question"], _field(engine, aid, 5)["question"]) == (
        QUESTION,
        WHY_QUESTION,
    )
    assert (stored_answer(engine, aid, 7).text, stored_answer(engine, aid, 5).text) == (
        ANSWER,
        NEW_WHY,
    )
    assert {(7, "question_7", ANSWER), (5, "Pourquoi Northwind ?", NEW_WHY)} <= set(fill)


@pytest.mark.parametrize(
    ("case", "field", "status"),
    [("file", 4, 422), ("unread", 8, 422), ("sent", 7, 409), ("form_reader", 7, 409)],
)
def test_a_file_box_an_unread_index_a_sent_application_or_a_form_reader_form_is_refused(
    tmp_path: Path, engine: Engine, case: str, field: int, status: int
):
    backend = Chrome(*_drafted())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, FORM_ASKED)
        with Session(engine) as session, session.begin():
            application = session.get_one(Application, aid)
            if case == "sent":
                move(session, application, ApplicationState.SENT, Actor.CANDIDATE)
            elif case == "form_reader":
                application.read_in_chrome_at = datetime.now(UTC)
        refused = _ask(client, aid, field=field)

    assert refused.status_code == status, refused.text
    assert all("question" not in f for f in get_application(engine, aid).form_fields or [])
    assert agent_names(backend) == ["drafting", "drafting_judge"]


def test_a_question_asked_after_drafting_failed_is_not_drafted_again_by_its_retry(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(
        AgentError("drafting", FailureKind.OVERLOADED), *redrafted(7, ANSWER), *drafted_answers()
    )

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        assert fill_actions(post_form(client, aid, FORM_ASKED)) == IDENTITY  # Drafting fails
        asked = _ask(client, aid)
        kept = get_application(engine, aid)
        start_code_fill(client)  # « Réessayer »: Drafting again
        application = get_application(engine, aid)

    assert asked.status_code == 200, asked.text
    assert (kept.state, bool(kept.draft_error)) == ("form_captured", True)  # still shown
    assert [q["field"] for q in _drafting_input(backend)["questions"]] == [5, 6]
    assert (application.state, application.draft_error) == ("answers_checked", None)
    answer = stored_answer(engine, aid, 7)
    assert (answer.text, answer.label, answer.status) == (ANSWER, QUESTION, "accepted")
    assert {"field": 7, "label": "question_7", "kind": "fill", "value": ANSWER} in (
        application.fill_plan or []
    )


def test_a_workday_page_joining_while_a_question_runs_fails_it_recorded_and_stores_nothing(
    tmp_path: Path, engine: Engine
):
    page, city = [ASKED], [read_field("Ville", "text")]
    blind = AgentResult(output={"answers": {"4": [{"text": BLIND, "facts": ["F3"]}]}}, usage=OPUS)
    backend = Held(blind, NOT_JUDGED, *redrafted(4, ANSWER))

    with code_fill_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = start_workday(client)
        assert fill_actions(post_workday_page(client, aid, FORM[:4])) == IDENTITY
        assert report_fills(client, aid, IDENTITY_HELD).status_code == 204
        read_locks(client)
        assert workday_answer(post_workday_page(client, aid, FORM[:4])) == "turn"
        assert workday_answer(post_workday_page(client, aid, page)) == "wait"
        assert fill_actions(post_workday_page(client, aid, page)) == [(0, "question_7", BLIND)]
        assert report_fills(client, aid, {0: "held"}).status_code == 204
        backend.free.clear()
        asking = pool.submit(_ask, client, aid, 0)
        try:
            assert backend.drafting.wait(10)
            read_locks(client)
            assert workday_answer(post_workday_page(client, aid, page)) == "turn"
            assert post_workday_page(client, aid, city).status_code == 200  # joins
        finally:
            backend.free.set()
        asked = asking.result(30)

    application = get_application(engine, aid)
    assert asked.status_code == 502, asked.text
    assert application.draft_error
    assert "question" not in (application.form_fields or [])[4]
    assert stored_answer(engine, aid, 4).text == BLIND
