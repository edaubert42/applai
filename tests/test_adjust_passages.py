"""A rewrite writes several passages of one text again, each in its own run, the rest of the
text byte for byte (#1229). In the real app on a real database; the models are mocked."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from answer_rewriting import (
    LETTER,
    NOT_JUDGED,
    answer_labels,
    lettered,
    paragraph,
    redrafted,
    stored_answer,
)
from chrome_reading import Chrome, get_application
from code_filling import (
    ALL_HELD,
    PLANNED,
    agent_names,
    code_fill_client,
    fill_actions,
    planned_application,
    post_form,
    report_fills,
)
from code_filling import engine as engine  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentSpec, FailureKind, Usage
from applai.models import Application, DraftAnswer, WritingRule
from applai.orchestrator import Actor, ApplicationState, move

FORM = [*PLANNED, LETTER]  # the letter is field 7
SECOND, THIRD = " ".join(paragraph(2)), " ".join(paragraph(3))
NEW_SECOND, NEW_THIRD = " ".join(paragraph(4)), " ".join(paragraph(5))
TICKED = [(SECOND, "plus concret"), (THIRD, "plus court")]
LABELS = [("remark", True, SECOND, "plus concret"), ("remark", True, THIRD, "plus court")]
MISSING = AgentResult(
    output={"answers": {"7": {"missing": "No fact says it."}}}, usage=Usage(model="claude-opus-5-5")
)
TOO_LONG = redrafted(7, *paragraph(5), *paragraph(6))[0]  # the letter's body over its words


class Meanwhile(Chrome):
    """The models; as the rewrite's second passage is drafted, then runs first."""

    def __init__(self, *results: AgentResult | Exception) -> None:
        super().__init__(*results)
        self.then: Callable[[], None] = lambda: None
        self.at = 2  # the drafting runs done when `then` runs

    def run(self, spec: AgentSpec) -> AgentResult:
        if spec.name == "drafting" and agent_names(self).count("drafting") == self.at:
            self.then()
        return super().run(spec)


def _passages() -> list[AgentResult | Exception]:
    """The rewrite's runs: the second paragraph's, the third's, then the judge's, which fails."""
    return [redrafted(7, *paragraph(4))[0], redrafted(7, *paragraph(5))[0], NOT_JUDGED]


def _rewrite(client: TestClient, engine: Engine, aid: int, ticked: list[Any], **more: Any) -> Any:
    answer_id = stored_answer(engine, aid, 7).id
    remarks = [
        {"answer_id": answer_id, "passage": passage, "text": text, "only_passage": True} | more
        for passage, text in ticked
    ]
    return client.post(f"/api/applications/{aid}/rewrite", json={"remarks": remarks})


def _rules(engine: Engine) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count(WritingRule.id))) or 0


def _kept(answer: DraftAnswer) -> tuple[Any, ...]:
    return answer.text, answer.edited_text, answer.sentences, answer.status


def test_two_passages_of_a_letter_are_both_replaced_the_rest_byte_for_byte_judged_once(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*lettered(), *_passages())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, FORM)
        before = stored_answer(engine, aid, 7).text
        rewrite = _rewrite(client, engine, aid, TICKED)

    answer = stored_answer(engine, aid, 7)
    assert rewrite.status_code == 200, rewrite.text
    assert before.split("\n\n")[2:4] == [SECOND, THIRD]
    assert answer.text == before.replace(SECOND, NEW_SECOND).replace(THIRD, NEW_THIRD)
    body = [[s["text"] for s in answer.sentences if s["paragraph"] == n] for n in range(3)]
    assert body == [paragraph(1), paragraph(4), paragraph(5)]
    assert answer_labels(engine, aid) == LABELS
    assert agent_names(backend)[2:] == ["drafting", "drafting", "drafting_judge"]
    asked = [json.loads(backend.specs[n].input)["rejected"] for n in (2, 3)]
    assert [(a["text"], a["passage"], a["remarks"]) for a in asked] == [
        (before, SECOND, [{"passage": SECOND, "text": "plus concret"}]),
        (before, THIRD, [{"passage": THIRD, "text": "plus court"}]),
    ]


@pytest.mark.parametrize("over", [0, 1])
def test_passages_in_a_box_with_a_limit_are_given_the_room_the_rest_of_the_text_leaves(
    tmp_path: Path, engine: Engine, over: int
):
    limit, body = 2000, "\n\n".join([" ".join(paragraph(1)), SECOND, THIRD])
    before = f"Madame, Monsieur,\n\n{body}\n\nCordialement,\nJeanne Dupont"
    each = (limit - len(before)) // 2  # of what is free, for each of the two passages
    rooms, long = [len(SECOND) + each, len(THIRD) + each], "livraisons " * limit
    new = [long[: rooms[0] - 1] + ".", long[: rooms[1] - 1 + 2 * over] + "."]  # as told, or over
    backend = Chrome(*lettered(), redrafted(7, new[0])[0], *redrafted(7, new[1]))
    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, [*PLANNED, {**LETTER, "max_chars": limit}])
        assert stored_answer(engine, aid, 7).text == before
        rewrite = _rewrite(client, engine, aid, TICKED)

    asked = [json.loads(backend.specs[n].input)["questions"][0]["max_chars"] for n in (2, 3)]
    assert asked == rooms
    text = stored_answer(engine, aid, 7).text
    if over:  # refused whole, the text as it was
        assert (rewrite.status_code, text) == (502, before)
        assert f"more than {limit}" in (get_application(engine, aid).draft_error or "")
    else:
        assert rewrite.status_code == 200, rewrite.text
        assert text == before.replace(SECOND, new[0]).replace(THIRD, new[1])
        assert limit - 1 <= len(text) <= limit


def test_on_copilot_past_drafted_the_fill_takes_the_final_text_and_its_report_goes_once(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*lettered(), LookupError("review"), *_passages())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, FORM)
        assert report_fills(client, aid, ALL_HELD | {7: "held"}).status_code == 204
        rewrite = _rewrite(client, engine, aid, TICKED)
        reports = get_application(engine, aid).code_fill_reports
        fill = post_form(client, aid, FORM)

    final = stored_answer(engine, aid, 7).text
    assert rewrite.status_code == 200, rewrite.text
    assert NEW_SECOND in final and NEW_THIRD in final
    assert reports == {f"1:{i}": "held" for i in ALL_HELD}
    assert fill_actions(fill) == [(7, LETTER["label"], final)]
    filled = get_application(engine, aid).filled_fields or []
    assert [e["value"] for e in filled if e["field"] == 7] == [final]


@pytest.mark.parametrize(
    ("failure", "named"),
    [(AgentError("drafting", FailureKind.OVERLOADED), True), (MISSING, True), (TOO_LONG, False)],
)
def test_a_failed_second_passage_keeps_the_text_and_the_same_rewrite_again_replaces_it_once(
    tmp_path: Path, engine: Engine, failure: AgentResult | Exception, named: bool
):
    first = redrafted(7, *paragraph(4))[0]
    backend = Chrome(*lettered(), first, failure, *_passages())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, FORM)
        before = _kept(stored_answer(engine, aid, 7))
        failed = _rewrite(client, engine, aid, TICKED)
        kept, error = _kept(stored_answer(engine, aid, 7)), get_application(engine, aid).draft_error
        labels = answer_labels(engine, aid)
        again = _rewrite(client, engine, aid, TICKED)

    assert (failed.status_code, again.status_code) == (502, 200), again.text
    assert kept == before and labels == []
    assert error and ("passage 2" in error) == named
    assert stored_answer(engine, aid, 7).text == before[0].replace(SECOND, NEW_SECOND).replace(
        THIRD, NEW_THIRD
    )
    assert answer_labels(engine, aid) == LABELS
    assert get_application(engine, aid).draft_error is None


def test_kept_remarks_of_a_failed_rewrite_are_writing_rules_once_after_the_second_post(
    tmp_path: Path, engine: Engine
):
    failure = AgentError("drafting", FailureKind.OVERLOADED)
    backend = Chrome(*lettered(), redrafted(7, *paragraph(4))[0], failure, *_passages())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, FORM)
        failed = _rewrite(client, engine, aid, TICKED)
        after_failure = _rules(engine)
        again = _rewrite(client, engine, aid, TICKED)

    assert (failed.status_code, again.status_code) == (502, 200)
    assert (after_failure, _rules(engine)) == (2, 2)


@pytest.mark.parametrize(
    "ticked",
    [
        [(SECOND, "plus concret"), (paragraph(2)[4], "plus court")],  # inside the first
        [(SECOND, "plus concret"), (SECOND, "plus court")],
        [(SECOND + "\n\n" + paragraph(3)[0], "plus concret"), (THIRD, "plus court")],
        "mixed",
    ],
)
def test_overlapping_passages_or_a_mix_on_one_answer_are_refused_before_any_run(
    tmp_path: Path, engine: Engine, ticked: list[Any] | str
):
    backend = Chrome(*lettered())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, FORM)
        before = _kept(stored_answer(engine, aid, 7))
        if ticked == "mixed":
            answer_id = stored_answer(engine, aid, 7).id
            remarks = [
                {"answer_id": answer_id, "passage": p, "text": t, "only_passage": p == SECOND}
                for p, t in TICKED
            ]
            refused = client.post(f"/api/applications/{aid}/rewrite", json={"remarks": remarks})
        else:
            refused = _rewrite(client, engine, aid, list(ticked))

    assert refused.status_code == 422, refused.text
    assert agent_names(backend) == ["drafting", "drafting_judge"]
    assert _kept(stored_answer(engine, aid, 7)) == before
    assert (answer_labels(engine, aid), _rules(engine)) == ([], 0)


def test_an_answer_edited_while_its_passages_are_drafted_is_not_replaced_and_draft_error_says_so(
    tmp_path: Path, engine: Engine
):
    backend = Meanwhile(*lettered(), *_passages())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, FORM)
        answer_id = stored_answer(engine, aid, 7).id

        def edit() -> None:
            with Session(engine) as session, session.begin():
                session.get_one(DraftAnswer, answer_id).edited_text = "Ma propre lettre."

        backend.then = edit
        before = stored_answer(engine, aid, 7).text
        failed = _rewrite(client, engine, aid, TICKED)

    answer = stored_answer(engine, aid, 7)
    assert failed.status_code == 502
    assert (answer.text, answer.edited_text) == (before, "Ma propre lettre.")
    assert "changed" in (get_application(engine, aid).draft_error or "")
    assert answer_labels(engine, aid) == []


@pytest.mark.parametrize("ended", [ApplicationState.SENT, ApplicationState.DROPPED])
def test_an_application_sent_or_dropped_while_its_passages_are_drafted_keeps_its_text(
    tmp_path: Path, engine: Engine, ended: ApplicationState
):
    backend = Meanwhile(*lettered(), *_passages())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, FORM)

        def end() -> None:
            with Session(engine) as session, session.begin():
                move(session, session.get_one(Application, aid), ended, Actor.CANDIDATE)

        backend.then = end
        before = _kept(stored_answer(engine, aid, 7))
        failed = _rewrite(client, engine, aid, TICKED)

    assert failed.status_code == 502
    assert _kept(stored_answer(engine, aid, 7)) == before
    assert answer_labels(engine, aid) == []


@pytest.mark.parametrize(("first", "second"), [(3, 5), (4, 2)])  # either repeats the other's
def test_a_sentence_written_for_one_passage_is_not_taken_for_the_other_passages_own(
    tmp_path: Path, engine: Engine, first: int, second: int
):
    runs = [redrafted(7, *paragraph(first))[0], redrafted(7, *paragraph(second))[0], NOT_JUDGED]
    backend = Chrome(*lettered(), *runs)

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, FORM)
        rewrite = _rewrite(client, engine, aid, TICKED)

    answer = stored_answer(engine, aid, 7)
    assert rewrite.status_code == 200, rewrite.text
    body = [[s["text"] for s in answer.sentences if s["paragraph"] == n] for n in range(3)]
    assert body == [paragraph(1), paragraph(first), paragraph(second)]
    assert answer.text.split("\n\n")[2:4] == [" ".join(paragraph(n)) for n in (first, second)]


def test_a_letter_edited_during_another_answers_run_keeps_the_edit_and_is_not_garbled(
    tmp_path: Path, engine: Engine
):
    backend = Meanwhile(*lettered(), *redrafted(5, "Une autre raison."), *_passages())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, FORM)
        letter, why = stored_answer(engine, aid, 7), stored_answer(engine, aid, 5)

        def edit() -> None:
            with Session(engine) as session, session.begin():
                session.get_one(DraftAnswer, letter.id).edited_text = "Ma propre lettre."

        backend.then, backend.at = edit, 1  # while the other answer is drafted
        remarks = [{"answer_id": why.id, "passage": why.text, "text": "autre"}] + [
            {"answer_id": letter.id, "passage": p, "text": t, "only_passage": True}
            for p, t in TICKED
        ]
        failed = client.post(f"/api/applications/{aid}/rewrite", json={"remarks": remarks})

    answer = stored_answer(engine, aid, 7)
    assert failed.status_code == 502
    assert agent_names(backend).count("drafting") == 2  # no run for the letter's passages
    assert (answer.text, answer.edited_text) == (letter.text, "Ma propre lettre.")
    assert answer.status == letter.status
