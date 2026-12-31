"""Code fill on Workday (ADR 0019): a page whose plan holds whole is turned, the next page read
joins the form and goes through its own answers gate, up to the page showing « Submit ». In the
real app on a real database; the models are mocked."""

from pathlib import Path
from typing import Any

import pytest
from chrome_reading import EXTENSION, Chrome, get_application
from code_filling import (
    ALL_HELD,
    FILLED,
    FORM,
    IDENTITY,
    IDENTITY_HELD,
    PLANNED,
    TAB,
    URL,
    WHY_TEXT,
    agent_names,
    code_fill_client,
    drafted_answers,
    fill_actions,
    overlapping_calls,
    planned_application,
    read_field,
    read_locks,
    report_fills,
    state_moves,
)
from code_filling import engine as engine  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from workday_pages import post_workday_page, start_workday, workday_answer

from applai.agents import AgentResult, AgentSpec, Usage

IDENTITY_PAGE = FORM[:4]  # « My Information »
QUESTION_PAGE = [read_field("Pourquoi Northwind ?", "textarea")]  # the site's own question
JOINED = ("answers_checked", "form_captured", "form_capture")
BROKEN = "skills: [Python, SQL\n"  # never closed: applAI cannot read it


def _drafted() -> list[AgentResult]:
    """Drafting's run on the question page, the form's field 4, then its judge's."""
    answers = {"4": [{"text": WHY_TEXT, "facts": ["F3"]}]}
    judged = {"verdicts": [{"supported": True, "reason": None}]}
    return [
        AgentResult(output={"answers": answers}, usage=Usage(model="claude-opus-5-5")),
        AgentResult(output=judged, usage=Usage(model="claude-haiku-5-5")),
    ]


def _turned(client: TestClient, aid: int) -> None:
    """« My Information » filled by code, its report held, then turned."""
    assert fill_actions(post_workday_page(client, aid, IDENTITY_PAGE)) == IDENTITY
    assert report_fills(client, aid, IDENTITY_HELD).status_code == 204
    read_locks(client)  # no form_filler: code turns the page
    assert workday_answer(post_workday_page(client, aid, IDENTITY_PAGE)) == "turn"


def _stored(fields: list[dict[str, Any]], page: int) -> list[dict[str, Any]]:
    return [{k: v for k, v in f.items() if v is not None} | {"page": page} for f in fields]


def test_a_workday_form_is_filled_page_after_page_up_to_the_page_that_shows_submit(
    tmp_path: Path,
    engine: Engine,
):
    backend = Chrome(*_drafted())  # Review finds no result: it fails, after its one start

    with code_fill_client(tmp_path, backend) as client:
        aid = start_workday(client)
        _turned(client, aid)
        joined = workday_answer(
            post_workday_page(client, aid, QUESTION_PAGE)
        )  # Drafting and the plan run after it
        fill = post_workday_page(client, aid, QUESTION_PAGE)
        held = report_fills(client, aid, {0: "held"})
        state = get_application(engine, aid).state
        read_locks(client)
        done = workday_answer(
            post_workday_page(client, aid, [], send=True)
        )  # « Review », showing « Submit »
        after = workday_answer(post_workday_page(client, aid, [], send=True))

    application = get_application(engine, aid)
    assert joined == "wait"
    assert fill_actions(fill) == [(0, "Pourquoi Northwind ?", WHY_TEXT)]  # at its index in the page
    assert (held.status_code, state) == (204, "answers_checked")
    assert (done, after) == ("done", "done")
    assert application.form_fields == _stored(IDENTITY_PAGE, 1) + _stored(QUESTION_PAGE, 2)
    assert state_moves(engine, aid).count(JOINED) == 1
    assert state_moves(engine, aid).count(FILLED) == 1
    assert application.filled_fields == [
        {"field": i, "value": value, "file": None, "unfilled": None} for i, _, value in IDENTITY
    ] + [{"field": 4, "value": WHY_TEXT, "file": None, "unfilled": None}]
    assert application.code_fill_reports == {f"1:{i}": "held" for i in range(4)} | {"2:0": "held"}
    assert agent_names(backend) == ["drafting", "drafting_judge", "review"]  # no form_filler


def _limited(fields: list[dict[str, Any]], limit: int | None) -> list[dict[str, Any]]:
    typed = ("text", "textarea")
    return [f | {"max_chars": limit} if limit and f["type"] in typed else f for f in fields]


@pytest.mark.parametrize(("before", "now"), [(None, 80), (80, None), (80, 90)])
def test_a_stored_page_read_again_with_another_limit_is_the_same_page_and_never_joins_twice(
    tmp_path: Path, engine: Engine, before: int | None, now: int | None
):
    first, second = _limited(IDENTITY_PAGE, before), _limited(QUESTION_PAGE, before)
    with code_fill_client(tmp_path, Chrome(*_drafted())) as client:
        aid = start_workday(client)
        post_workday_page(client, aid, first)
        assert report_fills(client, aid, IDENTITY_HELD).status_code == 204
        read_locks(client)
        turn = workday_answer(post_workday_page(client, aid, _limited(IDENTITY_PAGE, now)))
        joined = workday_answer(post_workday_page(client, aid, second))
        fill = post_workday_page(client, aid, _limited(QUESTION_PAGE, now))
        assert report_fills(client, aid, {0: "held"}).status_code == 204
        read_locks(client)
        back = workday_answer(post_workday_page(client, aid, _limited(IDENTITY_PAGE, now)))
        last = workday_answer(post_workday_page(client, aid, _limited(QUESTION_PAGE, now)))

    assert (turn, joined, back, last) == ("turn", "wait", "wait", "turn")
    assert fill_actions(fill) == [(0, "Pourquoi Northwind ?", WHY_TEXT)]
    assert get_application(engine, aid).form_fields == _stored(first, 1) + _stored(second, 2)
    assert state_moves(engine, aid).count(JOINED) == 1


class _BreaksWorkday(Chrome):
    """The models, workday.yaml broken while Drafting runs: the plan after it fails."""

    def __init__(self, data_dir: Path, *results: AgentResult) -> None:
        super().__init__(*results)
        self.data_dir = data_dir

    def run(self, spec: AgentSpec) -> AgentResult:
        if spec.name == "drafting":
            (self.data_dir / "workday.yaml").write_text(BROKEN, encoding="utf-8")
        return super().run(spec)


def test_a_page_whose_plan_fails_keeps_its_error_never_turns_and_its_next_post_plans_it_again(
    tmp_path: Path,
    engine: Engine,
):
    backend = _BreaksWorkday(tmp_path, *_drafted())

    with code_fill_client(tmp_path, backend) as client:
        aid = start_workday(client)
        _turned(client, aid)
        post_workday_page(client, aid, QUESTION_PAGE)
        failed = get_application(engine, aid)
        broken = workday_answer(
            post_workday_page(client, aid, QUESTION_PAGE)
        )  # planned again: it fails again
        kept = get_application(engine, aid)
        (tmp_path / "workday.yaml").unlink()  # the candidate removes it
        planned = workday_answer(post_workday_page(client, aid, QUESTION_PAGE))
        fill = post_workday_page(client, aid, QUESTION_PAGE)

    application = get_application(engine, aid)
    assert (failed.state, failed.fill_plan) == ("answers_checked", None)
    assert "workday.yaml" in (failed.fill_error or "")
    assert broken == "done"  # no turn
    assert (kept.state, kept.fill_error, kept.form_fields) == (
        "answers_checked",
        failed.fill_error,
        failed.form_fields,
    )
    assert planned == "done"  # planned again, in the background: no turn
    assert fill_actions(fill) == [(0, "Pourquoi Northwind ?", WHY_TEXT)]
    assert application.form_fields == _stored(IDENTITY_PAGE, 1) + _stored(QUESTION_PAGE, 2)
    assert (application.fill_error, state_moves(engine, aid).count(JOINED)) == (None, 1)
    assert agent_names(backend) == ["drafting", "drafting_judge"]  # drafted once


def test_the_same_page_posted_twice_at_once_is_stored_once_and_drafted_once(
    tmp_path: Path,
    engine: Engine,
):
    backend = Chrome(*_drafted())

    with code_fill_client(tmp_path, backend) as client:
        aid = start_workday(client)
        _turned(client, aid)
        answers = overlapping_calls(
            client,
            lambda: post_workday_page(client, aid, QUESTION_PAGE),
            lambda: post_workday_page(client, aid, QUESTION_PAGE),
        )

    application = get_application(engine, aid)
    # The post that joins it waits; the other, once Drafting and the plan ended, may fill.
    given = {workday_answer(answer) for answer in answers}
    assert "wait" in given
    assert given <= {"wait", "fill"}
    assert application.form_fields == _stored(IDENTITY_PAGE, 1) + _stored(QUESTION_PAGE, 2)
    assert state_moves(engine, aid).count(JOINED) == 1
    assert agent_names(backend) == ["drafting", "drafting_judge"]


@pytest.mark.parametrize("fields", [PLANNED, QUESTION_PAGE])
def test_a_form_off_workday_is_never_answered_turn_and_no_read_joins_it(
    tmp_path: Path,
    engine: Engine,
    fields: list[dict[str, Any]],
):
    with code_fill_client(tmp_path, Chrome(*drafted_answers())) as client:
        aid = planned_application(client, engine)
        report_fills(client, aid, ALL_HELD)
        body = {"tab_id": TAB, "url": URL, "fields": fields, "send": False, "google_sign_in": False}
        posted = client.post(f"/api/browser/code-fills/{aid}", json=body, headers=EXTENSION)

    application = get_application(engine, aid)
    assert workday_answer(posted) == "done"
    assert (application.state, len(application.form_fields or [])) == ("filled", len(PLANNED))
    assert JOINED not in state_moves(engine, aid)
