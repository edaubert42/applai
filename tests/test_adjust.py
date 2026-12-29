# pyright: reportPrivateUsage=false
"""On copilot, an answer is adjusted on request, whole or one passage, and the page gets it
(#1046). In the real app on a real database; the models are mocked."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from answer_rewriting import (
    LETTER,
    WHY,
    Held,
    answer_labels,
    filled_application,
    lettered,
    paragraph,
    redrafted,
    rewrite_answer,
    stored_answer,
)
from chrome_filling import ADDRESS, filled_result, opens_its_tab
from chrome_reading import EXTENSION, Chrome, get_application
from code_filling import (
    ALL_HELD,
    NOON,
    PLANNED,
    WHY_TEXT,
    agent_names,
    code_fill_client,
    drafted_answers,
    fill_actions,
    planned_application,
    post_form,
    report_fills,
    start_code_fill,
)
from code_filling import engine as engine  # fixture
from copilot_sending import copilot_post
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, Usage
from applai.form import form_filler
from applai.models import Application, WritingRule
from applai.orchestrator import Actor, ApplicationState, move
from applai.pipeline.review import review_in_background

PASSAGE, REMARK = "120 entrepôts", "nomme Northwind"
NEW_WHY = "Northwind relie 120 entrepôts : j'en ai prévu les délais de livraison."


def _rules(engine: Engine) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count(WritingRule.id))) or 0


def test_a_remark_on_a_filled_copilot_answer_changes_it_labels_it_and_the_next_post_fills_it(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers(), LookupError("review"), *redrafted(5, NEW_WHY))

    with code_fill_client(tmp_path, backend) as client:
        aid = filled_application(client, engine)
        rewrite = rewrite_answer(client, aid, 5, PASSAGE, REMARK)
        fill = post_form(client, aid, PLANNED)

    assert rewrite.status_code == 200, rewrite.text
    assert stored_answer(engine, aid, 5).text == NEW_WHY
    assert answer_labels(engine, aid) == [("remark", True, PASSAGE, REMARK)]
    assert (fill.json()["answer"], fill_actions(fill)) == ("fill", [(*WHY, NEW_WHY)])
    application = get_application(engine, aid)
    assert application.state == ApplicationState.FILLED
    assert [e["value"] for e in application.filled_fields or [] if e["field"] == 5] == [NEW_WHY]


def test_only_passage_on_the_second_of_three_paragraphs_keeps_the_first_and_third_byte_for_byte(
    tmp_path: Path, engine: Engine
):
    second, new = " ".join(paragraph(2)), " ".join(paragraph(4))
    backend = Chrome(*lettered(), *redrafted(7, *paragraph(4)))

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, [*PLANNED, LETTER])
        before = stored_answer(engine, aid, 7).text
        rewrite = rewrite_answer(client, aid, 7, second, "plus concret", only_passage=True)
        fill = post_form(client, aid, [*PLANNED, LETTER])

    after = stored_answer(engine, aid, 7).text
    assert rewrite.status_code == 200, rewrite.text
    assert before.split("\n\n")[2] == second
    assert after == before.replace(second, new)
    assert after.split("\n\n")[1] == before.split("\n\n")[1]
    assert after.split("\n\n")[3:] == before.split("\n\n")[3:]
    asked = json.loads(backend.specs[-2].input)["rejected"]
    assert (asked["text"], asked["passage"]) == (before, second)
    assert (7, LETTER["label"], after) in fill_actions(fill)


@pytest.mark.parametrize("past", ["not_copilot", "sent"])
def test_a_rewrite_past_drafted_not_on_copilot_or_once_sent_is_refused_as_today(
    tmp_path: Path, engine: Engine, past: str
):
    backend = Chrome(*drafted_answers())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine)
        with Session(engine) as session, session.begin():
            application = session.get_one(Application, aid)
            if past == "sent":
                move(session, application, ApplicationState.SENT, Actor.CANDIDATE)
            else:
                application.copilot_at = None
        refused = rewrite_answer(client, aid, 5, PASSAGE, REMARK)

    assert refused.status_code == 409
    assert stored_answer(engine, aid, 5).text == WHY_TEXT
    assert agent_names(backend) == ["drafting", "drafting_judge"]
    assert answer_labels(engine, aid) == []


def test_an_answer_is_adjusted_once_the_candidate_took_over_before_the_fill_was_planned(
    tmp_path: Path, engine: Engine
):
    """Its plan ended with the takeover: none is waited for, and the page is handed nothing."""
    backend = Chrome(*drafted_answers(), *redrafted(5, NEW_WHY))
    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine)
        with Session(engine) as session, session.begin():
            application = session.get_one(Application, aid)
            application.fill_plan = application.fill_fields = None
        assert copilot_post(client, aid, "take-over", {"tab_id": 812}, headers=EXTENSION) == 204
        rewrite = rewrite_answer(client, aid, 5, PASSAGE, REMARK)
        assert (rewrite.status_code, post_form(client, aid, PLANNED).status_code) == (200, 409)
    assert stored_answer(engine, aid, 5).text == NEW_WHY


MISSING = AgentResult(
    output={"answers": {"5": {"missing": "No fact says it."}}}, usage=Usage(model="claude-opus-5-5")
)


NEW_PASSAGE = "les 120 entrepôts de Northwind"


@pytest.mark.parametrize(
    ("failure", "only_passage"),
    [(AgentError("drafting", FailureKind.OVERLOADED), False), (MISSING, False), (MISSING, True)],
)
def test_a_failed_drafting_keeps_the_text_shows_the_error_sends_nothing_and_its_retry_labels_once(
    tmp_path: Path, engine: Engine, failure: AgentResult | Exception, only_passage: bool
):
    new = WHY_TEXT.replace(PASSAGE, NEW_PASSAGE) if only_passage else NEW_WHY
    written = NEW_PASSAGE if only_passage else NEW_WHY
    backend = Chrome(*drafted_answers(), LookupError("review"), failure, *redrafted(5, written))

    with code_fill_client(tmp_path, backend) as client:
        aid = filled_application(client, engine)
        failed = rewrite_answer(client, aid, 5, PASSAGE, REMARK, only_passage=only_passage)
        kept = (stored_answer(engine, aid, 5).text, get_application(engine, aid).draft_error)
        draft = client.get(f"/api/applications/{aid}/draft").json()
        nothing = post_form(client, aid, PLANNED)
        again = rewrite_answer(client, aid, 5, PASSAGE, REMARK, only_passage=only_passage)
        fill = post_form(client, aid, PLANNED)

    assert failed.status_code == 502
    assert kept[0] == WHY_TEXT and kept[1] and draft["draft_error"] == kept[1]
    assert nothing.json() == {"answer": "done", "actions": []}
    assert again.status_code == 200, again.text
    assert (answer_labels(engine, aid), _rules(engine)) == ([("remark", True, PASSAGE, REMARK)], 1)
    assert get_application(engine, aid).draft_error is None
    assert fill_actions(fill) == [(*WHY, new)]


def test_two_rewrites_at_once_one_runs_the_other_is_refused_and_no_text_is_lost(
    tmp_path: Path, engine: Engine
):
    backend = Held(*drafted_answers(), *redrafted(5, NEW_WHY))

    with code_fill_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = planned_application(client, engine)
        backend.free.clear()
        first = pool.submit(rewrite_answer, client, aid, 5, PASSAGE, REMARK)
        try:
            assert backend.drafting.wait(10)
            second = rewrite_answer(client, aid, 5, "délais", "plus court")
        finally:
            backend.free.set()
        done = first.result(30)
        fill = post_form(client, aid, PLANNED)

    assert (done.status_code, second.status_code) == (200, 409)
    assert stored_answer(engine, aid, 5).text == NEW_WHY
    assert answer_labels(engine, aid) == [("remark", True, PASSAGE, REMARK)]
    assert (*WHY, NEW_WHY) in fill_actions(fill)


def test_a_report_while_a_rewrite_writes_is_kept_and_the_rewritten_field_is_sent_again(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers(), LookupError("review"), *redrafted(5, NEW_WHY))

    with code_fill_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = filled_application(client, engine)
        drafted, reported = list[str](), list[Any]()

        def report(_: Any, __: Any, statement: str, *___: Any) -> None:
            """Once Drafting ran, as the rewrite begins to write the answer it read, the extension
            reports field 6 not held."""
            if statement.startswith("UPDATE agent_runs"):
                drafted.append(statement)
            writes = statement.startswith(("BEGIN", "UPDATE", "INSERT"))
            if drafted and writes and not reported and "agent_runs" not in statement:
                reported.append(pool.submit(report_fills, client, aid, {6: "not_held"}))
                with suppress(TimeoutError):  # it waits while the rewrite holds the write lock
                    reported[0].result(1)

        event.listen(client.app.state.engine, "before_cursor_execute", report)  # type: ignore[attr-defined]
        try:
            rewrite = rewrite_answer(client, aid, 5, PASSAGE, REMARK)
        finally:
            event.remove(client.app.state.engine, "before_cursor_execute", report)  # type: ignore[attr-defined]
        answered = reported[0].result(30)
        fill = post_form(client, aid, PLANNED)

    assert (rewrite.status_code, answered.status_code) == (200, 204)
    held = {f"1:{i}": "held" for i in ALL_HELD if i != 5}
    assert get_application(engine, aid).code_fill_reports == held | {"1:6": "not_held"}
    assert fill_actions(fill) == [(*WHY, NEW_WHY)]


def test_a_rewrite_on_a_form_code_does_not_fill_is_stored_accepted_and_hands_the_page_nothing(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers(), LookupError("review"), *redrafted(5, NEW_WHY))

    with code_fill_client(tmp_path, backend) as client:
        aid = filled_application(client, engine)
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).read_in_chrome_at = datetime.now(UTC)
        before = get_application(engine, aid)
        rewrite = rewrite_answer(client, aid, 5, PASSAGE, REMARK)
        page = post_form(client, aid, PLANNED)

    assert rewrite.status_code == 200, rewrite.text
    answer, after = stored_answer(engine, aid, 5), get_application(engine, aid)
    assert (answer.text, answer.status, after.draft_error) == (NEW_WHY, "accepted", None)
    assert answer_labels(engine, aid) == [("remark", True, PASSAGE, REMARK)]
    assert page.json()["actions"] == []
    # What the page holds, which the send is compared with: the text copied there is an edit.
    assert after.filled_fields == before.filled_fields


def _given_again(
    engine: Engine, tmp_path: Path, aid: int, outcome: str | None = "typed"
) -> dict[str, Any]:
    """What the form_filler's run on a fill again is given for the answer's field, then typed
    there, or left for the outcome it reports (none: the field is not in its report), the old
    text named with a refusal."""
    result = filled_result()
    if outcome is not None:
        texts = {"typed": stored_answer(engine, aid, WHY[0]).text, "refused": WHY_TEXT}
        left = None if outcome == "typed" else outcome
        field = {"field": WHY[0], "value": texts.get(outcome), "file": None, "unfilled": left}
        result.output["fields"] = [*result.output["fields"], field]
    filler = Chrome(result, during=opens_its_tab(engine))
    runner = AgentRunner(filler)
    lock = runner.lock(form_filler.AGENT, application_id=aid)
    form_filler.fill_in_chrome(
        engine, tmp_path, runner, aid, ADDRESS, lock, lambda: NOON, review_in_background
    )
    [spec] = [s for s in filler.specs if s.name == "form_filler"]
    [action] = [a for a in json.loads(spec.input)["actions"] if a["field"] == WHY[0]]
    return action


TYPED = "Je connais Northwind depuis trois ans."
LAST_WHY = "Northwind livre depuis 120 entrepôts."


def _filled_by(engine: Engine, client: TestClient, agent: bool = True) -> int:
    """Northwind's form filled, by the agent, else by code."""
    aid = filled_application(client, engine)
    if agent:
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).read_in_chrome_at = datetime.now(UTC)
    return aid


def _save(client: TestClient, aid: int, *shown: str) -> None:
    """The extension's save of what the page shows, each minute."""
    for text in shown:
        page = {"fields": [{"label": WHY[1], "value": text}]}
        assert copilot_post(client, aid, "saved", page) == 204


def _ask_again(client: TestClient, aid: int) -> None:
    assert client.post(f"/api/applications/{aid}/fill-again").status_code == 204


@pytest.mark.parametrize(
    ("agent", "before", "after", "given"),
    [
        (True, [], [], NEW_WHY),
        # The page still holds the text the answer replaced.
        (True, [WHY_TEXT], [], NEW_WHY),
        (True, [WHY_TEXT], [f"{WHY_TEXT}\n"] * 2, NEW_WHY),
        (True, [TYPED], [TYPED], NEW_WHY),  # typed there by hand, then adjusted in the panel
        (True, [WHY_TEXT], [WHY_TEXT, NEW_WHY], NEW_WHY),  # copied into the page
        (True, [WHY_TEXT], [TYPED], TYPED),  # typed after the adjustment: their last word
        (True, [WHY_TEXT], [NEW_WHY, WHY_TEXT], WHY_TEXT),  # copied there, then put back
        (True, [WHY_TEXT], [TYPED, WHY_TEXT], WHY_TEXT),
        (False, [WHY_TEXT], [], NEW_WHY),  # code puts the new text in the page at once
        (False, [WHY_TEXT], [WHY_TEXT], WHY_TEXT),  # so the old one was put back
    ],
)
def test_a_form_filled_again_after_a_rewrite_is_given_the_new_text_or_one_typed_since(
    tmp_path: Path, engine: Engine, agent: bool, before: list[str], after: list[str], given: str
):
    backend = Chrome(*drafted_answers(), LookupError("review"), *redrafted(5, NEW_WHY))

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled_by(engine, client, agent)
        url = {"url": get_application(engine, aid).form_url}
        _save(client, aid, *before)
        rewrite = rewrite_answer(client, aid, 5, PASSAGE, REMARK)
        _save(client, aid, *after)
        count = client.get("/api/browser/copilot", params=url, headers=EXTENSION).json()
        _ask_again(client, aid)
        action = _given_again(engine, tmp_path, aid)

    assert (rewrite.status_code, count["fill_count"]) == (200, 1), rewrite.text
    assert action == {"field": 5, "label": WHY[1], "kind": "fill", "value": given}


def test_a_fill_again_after_two_adjustments_is_given_the_last_one_not_the_text_the_page_kept(
    tmp_path: Path, engine: Engine
):
    drafts = [*redrafted(5, NEW_WHY), *redrafted(5, LAST_WHY)]
    backend = Chrome(*drafted_answers(), LookupError("review"), *drafts)

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled_by(engine, client)
        for _ in range(2):
            assert rewrite_answer(client, aid, 5, PASSAGE, REMARK).status_code == 200
            _save(client, aid, WHY_TEXT)
        _ask_again(client, aid)
        action = _given_again(engine, tmp_path, aid)

    assert action["value"] == LAST_WHY


def test_an_old_text_put_back_once_a_fill_again_typed_the_new_one_wins_at_the_next(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers(), LookupError("review"), *redrafted(5, NEW_WHY))
    given = list[str]()

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled_by(engine, client)
        _save(client, aid, WHY_TEXT)
        assert rewrite_answer(client, aid, 5, PASSAGE, REMARK).status_code == 200
        for shown in ([WHY_TEXT], [], [WHY_TEXT]):  # the second fill: nothing saved since
            _save(client, aid, *shown)
            _ask_again(client, aid)
            given.append(_given_again(engine, tmp_path, aid)["value"])

    assert given == [NEW_WHY, NEW_WHY, WHY_TEXT]


@pytest.mark.parametrize("outcome", ["not_found", "refused", None])
def test_an_old_text_a_fill_again_left_in_the_page_never_wins_over_the_adjusted_one(
    tmp_path: Path, engine: Engine, outcome: str | None
):
    backend = Chrome(*drafted_answers(), LookupError("review"), *redrafted(5, NEW_WHY))
    given = list[str]()

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled_by(engine, client)
        assert rewrite_answer(client, aid, 5, PASSAGE, REMARK).status_code == 200
        for shown in ([], [WHY_TEXT], [NEW_WHY, WHY_TEXT]):  # at last copied, then put back
            _save(client, aid, *shown)
            _ask_again(client, aid)
            given.append(_given_again(engine, tmp_path, aid, outcome)["value"])

    assert given == [NEW_WHY, NEW_WHY, WHY_TEXT]


def test_a_text_put_back_after_adjusting_back_to_the_first_one_wins_at_the_next_fill(
    tmp_path: Path, engine: Engine
):
    drafts = [*redrafted(5, NEW_WHY), *redrafted(5, WHY_TEXT)]
    backend = Chrome(*drafted_answers(), LookupError("review"), *drafts)

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled_by(engine, client)
        for _ in range(2):  # the second one writes the first text again, which the page shows
            assert rewrite_answer(client, aid, 5, PASSAGE, REMARK).status_code == 200
            _save(client, aid, WHY_TEXT)
        _save(client, aid, NEW_WHY)
        _ask_again(client, aid)
        action = _given_again(engine, tmp_path, aid)

    assert action["value"] == NEW_WHY


def test_a_rewrite_while_a_save_of_the_page_writes_is_kept(tmp_path: Path, engine: Engine):
    drafts = [*redrafted(5, NEW_WHY), *redrafted(5, LAST_WHY)]
    backend = Chrome(*drafted_answers(), LookupError("review"), *drafts)

    with code_fill_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = _filled_by(engine, client)
        assert rewrite_answer(client, aid, 5, PASSAGE, REMARK).status_code == 200
        rewrites = list[Any]()

        def adjust(_: Any, __: Any, statement: str, *___: Any) -> None:
            """The save read the application; the answer is adjusted before it writes."""
            if statement.startswith("UPDATE applications") and not rewrites:
                rewrites.append(pool.submit(rewrite_answer, client, aid, 5, PASSAGE, REMARK))
                with suppress(TimeoutError):  # it waits while the save holds the write lock
                    rewrites[0].result(2)

        event.listen(client.app.state.engine, "before_cursor_execute", adjust)  # type: ignore[attr-defined]
        try:
            _save(client, aid, NEW_WHY)
        finally:
            event.remove(client.app.state.engine, "before_cursor_execute", adjust)  # type: ignore[attr-defined]
        assert rewrites[0].result(30).status_code == 200
        _ask_again(client, aid)
        action = _given_again(engine, tmp_path, aid)

    assert (stored_answer(engine, aid, 5).text, action["value"]) == (LAST_WHY, LAST_WHY)


@pytest.mark.parametrize("meanwhile", ["sent", "planning"])
def test_a_rewrite_on_a_form_code_does_not_fill_is_refused_once_sent_or_while_its_fill_is_planned(
    tmp_path: Path, engine: Engine, meanwhile: str
):
    backend = Held(*drafted_answers(), LookupError("review"), *redrafted(5, NEW_WHY))

    with code_fill_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = filled_application(client, engine)
        backend.free.clear()
        refused = pool.submit(rewrite_answer, client, aid, 5, PASSAGE, REMARK)
        try:
            assert backend.drafting.wait(10)
            with Session(engine) as session, session.begin():
                application = session.get_one(Application, aid)
                application.read_in_chrome_at = datetime.now(UTC)
                if meanwhile == "sent":
                    move(session, application, ApplicationState.SENT, Actor.CANDIDATE)
                else:
                    application.fill_plan = None
        finally:
            backend.free.set()
        assert refused.result(30).status_code == 502

    assert stored_answer(engine, aid, 5).text == WHY_TEXT
    assert answer_labels(engine, aid) == []


@pytest.mark.parametrize("passage", [PASSAGE, "délais ", " de livraison"])
def test_a_passage_inside_a_sentence_keeps_the_sentences_matching_the_text(
    tmp_path: Path, engine: Engine, passage: str
):
    backend = Chrome(*drafted_answers(), LookupError("review"), *redrafted(5, NEW_PASSAGE))

    with code_fill_client(tmp_path, backend) as client:
        aid = filled_application(client, engine)
        done = rewrite_answer(client, aid, 5, passage, REMARK, only_passage=True)

    answer = stored_answer(engine, aid, 5)
    assert done.status_code == 200, done.text
    assert " ".join(s["text"] for s in answer.sentences) == answer.text


def test_an_instruction_after_a_failed_first_drafting_keeps_its_error_for_the_page(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(AgentError("drafting", FailureKind.OVERLOADED))

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        post_form(client, aid, PLANNED)
        failed = get_application(engine, aid)
        rewrite = client.post(f"/api/applications/{aid}/rewrite", json={"instruction": "court"})

    assert failed.state in ("created", "form_captured") and failed.draft_error
    assert rewrite.status_code == 200, rewrite.text
    assert get_application(engine, aid).draft_error == failed.draft_error
