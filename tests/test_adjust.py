# pyright: reportPrivateUsage=false
"""On copilot, an answer is adjusted on request, whole or one passage, and the page gets it
(#1046). In the real app on a real database; the models are mocked."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from chrome_reading import Chrome, get_application
from code_filling import (
    ALL_HELD,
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
    report_fills,
    start_code_fill,
)
from code_filling import engine as engine  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentSpec, FailureKind, Usage
from applai.models import Application, DraftAnswer, Label, WritingRule
from applai.orchestrator import Actor, ApplicationState, move

WHY = (5, "Pourquoi Northwind ?")
PASSAGE, REMARK = "120 entrepôts", "nomme Northwind"
NEW_WHY = "Northwind relie 120 entrepôts : j'en ai prévu les délais de livraison."
NOT_JUDGED = LookupError("the judge finds no result: the answer stays unjudged")


def _redrafted(field: int, *texts: str) -> list[AgentResult | Exception]:
    """Drafting's run writing a field's text again, then its judge's, which fails."""
    output = {"answers": {str(field): [{"text": text, "facts": ["F3"]} for text in texts]}}
    return [AgentResult(output=output, usage=Usage(model="claude-opus-5-5")), NOT_JUDGED]


def _filled(client: TestClient, engine: Engine) -> int:
    """Northwind's form planned, then filled whole by code; Review runs and fails."""
    aid = planned_application(client, engine)
    assert report_fills(client, aid, ALL_HELD).status_code == 204
    assert get_application(engine, aid).state == ApplicationState.FILLED
    return aid


def _answer(engine: Engine, aid: int, field: int) -> DraftAnswer:
    with Session(engine) as session:
        query = select(DraftAnswer).where(
            DraftAnswer.application_id == aid, DraftAnswer.field_index == field
        )
        return session.scalars(query).one()


def _rewrite(client: TestClient, aid: int, field: int, passage: str, text: str, **more: Any) -> Any:
    answer_id = _answer(client.app.state.engine, aid, field).id  # type: ignore[attr-defined]
    remark = {"answer_id": answer_id, "passage": passage, "text": text} | more
    return client.post(f"/api/applications/{aid}/rewrite", json={"remarks": [remark]})


def _labels(engine: Engine, aid: int) -> list[tuple[str, bool, str | None, str | None]]:
    with Session(engine) as session:
        query = select(Label).where(Label.application_id == aid, Label.level == "answers")
        return [(x.decision, x.correction, x.passage, x.note) for x in session.scalars(query)]


def _rules(engine: Engine) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count(WritingRule.id))) or 0


def test_a_remark_on_a_filled_copilot_answer_changes_it_labels_it_and_the_next_post_fills_it(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers(), LookupError("review"), *_redrafted(5, NEW_WHY))

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        rewrite = _rewrite(client, aid, 5, PASSAGE, REMARK)
        fill = post_form(client, aid, PLANNED)

    assert rewrite.status_code == 200, rewrite.text
    assert _answer(engine, aid, 5).text == NEW_WHY
    assert _labels(engine, aid) == [("remark", True, PASSAGE, REMARK)]
    assert (fill.json()["answer"], fill_actions(fill)) == ("fill", [(*WHY, NEW_WHY)])
    application = get_application(engine, aid)
    assert application.state == ApplicationState.FILLED
    assert [e["value"] for e in application.filled_fields or [] if e["field"] == 5] == [NEW_WHY]


LETTER = read_field("Lettre de motivation", "textarea")


def _paragraph(n: int) -> list[str]:
    """A letter's paragraph of 5 sentences, 70 words: 3 of them make a letter's body."""
    return [
        f"Chez Northwind, le projet {n}{k} a réduit de {k} jours les délais de livraison mesurés."
        for k in range(1, 6)
    ]


def _lettered() -> list[AgentResult | Exception]:
    """Drafting's run, answering both questions and the letter, then its judge's, which fails."""
    answers = {
        "5": [{"text": WHY_TEXT, "facts": ["F3"]}],
        "6": [{"text": WHEN_TEXT, "facts": ["F3"]}],
    }
    letter = [[{"text": t, "facts": ["F3"]} for t in _paragraph(n)] for n in (1, 2, 3)]
    output = {"answers": answers, "cover_letter": letter, "formal": False}
    return [AgentResult(output=output, usage=Usage(model="claude-opus-5-5")), NOT_JUDGED]


def test_only_passage_on_the_second_of_three_paragraphs_keeps_the_first_and_third_byte_for_byte(
    tmp_path: Path, engine: Engine
):
    second, new = " ".join(_paragraph(2)), " ".join(_paragraph(4))
    backend = Chrome(*_lettered(), *_redrafted(7, *_paragraph(4)))

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, [*PLANNED, LETTER])
        before = _answer(engine, aid, 7).text
        rewrite = _rewrite(client, aid, 7, second, "plus concret", only_passage=True)
        fill = post_form(client, aid, [*PLANNED, LETTER])

    after = _answer(engine, aid, 7).text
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
        refused = _rewrite(client, aid, 5, PASSAGE, REMARK)

    assert refused.status_code == 409
    assert _answer(engine, aid, 5).text == WHY_TEXT
    assert agent_names(backend) == ["drafting", "drafting_judge"]
    assert _labels(engine, aid) == []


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
    backend = Chrome(*drafted_answers(), LookupError("review"), failure, *_redrafted(5, written))

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        failed = _rewrite(client, aid, 5, PASSAGE, REMARK, only_passage=only_passage)
        kept = (_answer(engine, aid, 5).text, get_application(engine, aid).draft_error)
        draft = client.get(f"/api/applications/{aid}/draft").json()
        nothing = post_form(client, aid, PLANNED)
        again = _rewrite(client, aid, 5, PASSAGE, REMARK, only_passage=only_passage)
        fill = post_form(client, aid, PLANNED)

    assert failed.status_code == 502
    assert kept[0] == WHY_TEXT and kept[1] and draft["draft_error"] == kept[1]
    assert nothing.json() == {"answer": "done", "actions": []}
    assert again.status_code == 200, again.text
    assert (_labels(engine, aid), _rules(engine)) == ([("remark", True, PASSAGE, REMARK)], 1)
    assert get_application(engine, aid).draft_error is None
    assert fill_actions(fill) == [(*WHY, new)]


class _Held(Chrome):
    """The models, whose Drafting runs wait while free is cleared."""

    def __init__(self, *results: AgentResult | Exception) -> None:
        super().__init__(*results)
        self.free, self.drafting = threading.Event(), threading.Event()
        self.free.set()

    def run(self, spec: AgentSpec) -> AgentResult:
        if spec.name == "drafting" and not self.free.is_set():
            self.drafting.set()
            self.free.wait(30)
        return super().run(spec)


def test_two_rewrites_at_once_one_runs_the_other_is_refused_and_no_text_is_lost(
    tmp_path: Path, engine: Engine
):
    backend = _Held(*drafted_answers(), *_redrafted(5, NEW_WHY))

    with code_fill_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = planned_application(client, engine)
        backend.free.clear()
        first = pool.submit(_rewrite, client, aid, 5, PASSAGE, REMARK)
        try:
            assert backend.drafting.wait(10)
            second = _rewrite(client, aid, 5, "délais", "plus court")
        finally:
            backend.free.set()
        done = first.result(30)
        fill = post_form(client, aid, PLANNED)

    assert (done.status_code, second.status_code) == (200, 409)
    assert _answer(engine, aid, 5).text == NEW_WHY
    assert _labels(engine, aid) == [("remark", True, PASSAGE, REMARK)]
    assert (*WHY, NEW_WHY) in fill_actions(fill)


def test_a_report_while_a_rewrite_writes_is_kept_and_the_rewritten_field_is_sent_again(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers(), LookupError("review"), *_redrafted(5, NEW_WHY))

    with code_fill_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = _filled(client, engine)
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
            rewrite = _rewrite(client, aid, 5, PASSAGE, REMARK)
        finally:
            event.remove(client.app.state.engine, "before_cursor_execute", report)  # type: ignore[attr-defined]
        answered = reported[0].result(30)
        fill = post_form(client, aid, PLANNED)

    assert (rewrite.status_code, answered.status_code) == (200, 204)
    held = {f"1:{i}": "held" for i in ALL_HELD if i != 5}
    assert get_application(engine, aid).code_fill_reports == held | {"1:6": "not_held"}
    assert fill_actions(fill) == [(*WHY, NEW_WHY)]


def test_a_rewrite_on_a_form_the_form_reader_read_keeps_the_text_and_says_why(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers(), LookupError("review"), *_redrafted(5, NEW_WHY))

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).read_in_chrome_at = datetime.now(UTC)
        failed = _rewrite(client, aid, 5, PASSAGE, REMARK)

    assert failed.status_code == 502
    assert _answer(engine, aid, 5).text == WHY_TEXT
    assert get_application(engine, aid).draft_error


@pytest.mark.parametrize("passage", [PASSAGE, "délais ", " de livraison"])
def test_a_passage_inside_a_sentence_keeps_the_sentences_matching_the_text(
    tmp_path: Path, engine: Engine, passage: str
):
    backend = Chrome(*drafted_answers(), LookupError("review"), *_redrafted(5, NEW_PASSAGE))

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        done = _rewrite(client, aid, 5, passage, REMARK, only_passage=True)

    answer = _answer(engine, aid, 5)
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
