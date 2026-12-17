"""Reopen the answers: the candidate sends an application past the answers gate, before final
validation, back to drafted, to correct a text; its fill is forgotten and planned again once the
gate is passed again. In the real app; the models are mocked."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session
from test_form_filler import (  # type: ignore[import-not-found]
    CV,
    NAME,
    Chrome,
    _app,  # pyright: ignore[reportPrivateUsage]
    _application,  # pyright: ignore[reportPrivateUsage]
    _client,  # pyright: ignore[reportPrivateUsage]
    _filled,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    opens_its_tab,
)
from test_form_filler import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentResult, FakeBackend, Usage
from applai.models import CvChange, DraftAnswer, StateChange

pytestmark = pytest.mark.usefixtures("profile_with_cv")

NOW = datetime(2026, 12, 14, 9, 0)
Field = dict[str, Any]
WHY: Field = {"label": "Pourquoi Brightlake ?", "type": "textarea", "required": True, "options": []}
LETTER: Field = {"label": "Lettre de motivation", "type": "file", "required": False, "options": []}
FIELDS: list[Field] = [NAME, CV, WHY, LETTER]
SIX_YEARS = "Je suis data engineer depuis six ans."
FIXED = "Je suis data engineer depuis cinq ans."
LETTER_TEXT = "Madame, Monsieur,\n\nJe candidate au poste de data engineer.\n\nCordialement,"
PLAN: list[Field] = [{"field": 2, "label": WHY["label"], "kind": "fill", "value": SIX_YEARS}]
FORGOTTEN = ("fill_plan", "fill_fields", "filled_fields", "fill_choices", "unread_fields",
             "fill_error", "fill_failed_at", "fill_again_at", "review_problems", "review_error",
             "fast_apply_at", "fast_apply_stopped", "send_authorized_at")  # fmt: skip
REOPENS = ["answers_checked", "filled", "reviewed", "form_checked"]
STAYS = ["created", "form_captured", "drafted", "validated", "sent", "refused", "dropped"]


def _checked(engine: Engine, state: str, fields: list[Field] = FIELDS, **more: Any) -> int:
    """The fictional Brightlake application in state, its question accepted, its letter edited,
    its CV change accepted, filled and reviewed, fast apply stopped and its send authorized."""
    filled: dict[str, Any] = {
        "fill_plan": PLAN, "fill_fields": fields, "fill_failed_at": NOW,
        "filled_fields": [{"field": 2, "value": SIX_YEARS, "file": None, "unfilled": None}],
        "fill_choices": [], "unread_fields": [], "fill_error": "fill_agent_timeout",
        "fill_again_at": NOW, "review_problems": [], "review_error": "timeout",
        "fast_apply_at": NOW, "fast_apply_stopped": "fill_again", "send_authorized_at": NOW,
        "cv_photo": "without",  # tailored: a reopen does not tailor it again
    }  # fmt: skip
    application_id = _application(engine, state=state, form_fields=fields, **(filled | more))
    with Session(engine) as session, session.begin():
        session.add_all([
            DraftAnswer(user_id=1, application_id=application_id, kind="question", field_index=2,
                        label=WHY["label"], sentences=[{"text": SIX_YEARS, "facts": ["F1"]}],
                        text=SIX_YEARS, status="accepted", judge_issues=[]),
            DraftAnswer(user_id=1, application_id=application_id, kind="cover_letter",
                        field_index=3, label=LETTER["label"], sentences=[], text=LETTER_TEXT,
                        edited_text=LETTER_TEXT.replace("Je candidate", "Je postule"),
                        status="edited", judge_issues=[]),
            CvChange(user_id=1, application_id=application_id, op="reword",
                     path="experience[0].bullets[0]", old_text="Pipelines.",
                     new_text="Pipelines Airflow.", facts=["F1"], status="accepted"),
        ])  # fmt: skip
    return application_id


def _texts(engine: Engine, application_id: int) -> list[tuple[Any, ...]]:
    with Session(engine) as session:
        answers = session.scalars(select(DraftAnswer).where(
            DraftAnswer.application_id == application_id).order_by(DraftAnswer.id))  # fmt: skip
        changes = session.scalars(select(CvChange).where(
            CvChange.application_id == application_id))  # fmt: skip
        return [*((a.text, a.edited_text, a.status) for a in answers),
                *((c.new_text, c.edited_text, c.status) for c in changes)]  # fmt: skip


def _moves(engine: Engine, application_id: int) -> list[tuple[str | None, str, str]]:
    with Session(engine) as session:
        return [(c.from_state, c.to_state, c.actor) for c in session.scalars(
            select(StateChange).where(StateChange.application_id == application_id)
            .order_by(StateChange.id))]  # fmt: skip


def _reopen(client: TestClient, application_id: int) -> int:
    return client.post(f"/api/applications/{application_id}/reopen-answers").status_code


@pytest.mark.parametrize("state", REOPENS)
def test_reopening_moves_the_application_to_drafted_forgets_its_fill_and_keeps_its_texts(
    tmp_path: Path, engine: Engine, state: str
):
    application_id = _checked(engine, state)
    texts = _texts(engine, application_id)

    with _client(tmp_path, Chrome(), None) as client:
        reopened = _reopen(client, application_id)
        missing = client.post("/api/applications/999/reopen-answers").status_code

    application = _get(engine, application_id)
    assert (reopened, missing, application.state) == (204, 404, "drafted")
    assert {column: getattr(application, column) for column in FORGOTTEN} == dict.fromkeys(
        FORGOTTEN)  # fmt: skip
    assert _texts(engine, application_id) == texts
    assert _moves(engine, application_id) == [(state, "drafted", "candidate")]


def test_a_reopened_answer_is_edited_checked_again_and_the_new_plan_fills_the_edit(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine, "reviewed")
    [why, *_] = [row.id for row in _rows(engine, application_id)]
    url = f"/api/applications/{application_id}"

    with _client(tmp_path, Chrome(), None) as client:  # the watch's runner plans the fill
        reopened = _reopen(client, application_id)
        edited = client.post(f"{url}/draft/{why}", json={"decision": "edit", "text": FIXED})
        checked = client.post(f"{url}/answers-checked").status_code

    plan = _get(engine, application_id).fill_plan or []
    assert (reopened, edited.status_code, checked) == (204, 200, 204)
    assert {a["field"]: a["value"] for a in plan if a["kind"] == "fill"}[2] == FIXED
    assert [a["value"] for a in plan if a["field"] == 3] == ["cover_letter"]


def _rows(engine: Engine, application_id: int) -> list[DraftAnswer]:
    with Session(engine) as session:
        return list(session.scalars(select(DraftAnswer).where(
            DraftAnswer.application_id == application_id).order_by(DraftAnswer.id)))  # fmt: skip


@pytest.mark.parametrize("state", STAYS)
def test_reopening_is_refused_before_the_answers_gate_and_from_validated_on(
    tmp_path: Path, engine: Engine, state: str
):
    application_id = _checked(engine, state)
    before = _get(engine, application_id)

    with _client(tmp_path, Chrome(), None) as client:
        refused = _reopen(client, application_id)

    after = _get(engine, application_id)
    columns = ("state", "updated_at", *FORGOTTEN)
    assert refused == 409
    assert [getattr(after, c) for c in columns] == [getattr(before, c) for c in columns]
    assert _moves(engine, application_id) == []


def test_two_overlapping_reopens_move_the_application_once(tmp_path: Path, engine: Engine):
    application_id = _checked(engine, "form_checked")
    both_read = threading.Barrier(2, timeout=10)

    with _client(tmp_path, Chrome(), None) as client, ThreadPoolExecutor(2) as pool:

        def moving(_: Any, __: Any, statement: str, *___: Any) -> None:
            if statement.startswith("UPDATE applications SET state"):
                both_read.wait()  # neither moves it before both have read form_checked

        event.listen(client.app.state.engine, "before_cursor_execute", moving)  # type: ignore[attr-defined]
        calls = [pool.submit(_reopen, client, application_id) for _ in range(2)]
        answers = sorted(call.result(30) for call in calls)

    application = _get(engine, application_id)
    assert answers == [204, 409]
    assert (application.state, application.fill_plan, application.send_authorized_at) == (
        "drafted", None, None)  # fmt: skip
    assert _moves(engine, application_id) == [("form_checked", "drafted", "candidate")]


def test_a_fill_reported_after_the_reopen_is_not_recorded_and_nothing_reviews_it(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine, "answers_checked", filled_fields=None, fill_error=None,
                              fill_again_at=None, review_problems=None, review_error=None,
                              read_in_chrome_at=NOW)  # planned, waiting for its fill  # fmt: skip
    reopened: list[int] = []
    tab = opens_its_tab(engine)

    def during(settings: Path) -> None:  # the candidate reopens while the agent fills
        tab(settings)
        reopened.append(_reopen(client, application_id))

    backend = Chrome(_filled(), during=during)
    with _client(tmp_path, backend) as client:
        _fills(client)

    application = _get(engine, application_id)
    assert reopened == [204]
    assert (application.state, application.filled_fields, application.fill_error) == (
        "drafted", None, None)  # fmt: skip
    assert [spec.name for spec in backend.specs] == ["form_filler"]  # no review
    assert _moves(engine, application_id) == [("answers_checked", "drafted", "candidate")]


def test_a_review_arriving_after_the_reopen_is_not_recorded(tmp_path: Path, engine: Engine):
    application_id = _checked(engine, "filled", review_problems=None, review_error=None)
    usage = Usage(model="claude-sonnet-5-5", duration_ms=1, cost_usd=0.01)
    problem = {"severity": "blocking", "field": "CV", "message": "required_empty"}
    hold = threading.Event()
    backend = FakeBackend([AgentResult(output={"problems": [problem]}, usage=usage)], hold)

    app = _app(tmp_path, backend)
    with TestClient(app, base_url="http://127.0.0.1") as client, ThreadPoolExecutor(1) as pool:
        review = pool.submit(client.post, f"/api/applications/{application_id}/review")
        try:
            assert backend.started.wait(10)
            reopened = _reopen(client, application_id)
        finally:
            hold.set()
        asked = review.result(30).status_code

    application = _get(engine, application_id)
    assert (asked, reopened) == (202, 204)
    assert (application.state, application.review_problems, application.review_error) == (
        "drafted", None, None)  # fmt: skip
    assert _moves(engine, application_id) == [("filled", "drafted", "candidate")]


def test_a_form_read_page_by_page_reopens_the_answers_of_every_page(tmp_path: Path, engine: Engine):
    paged: list[Field] = [{**NAME, "page": 1}, {**CV, "page": 1}, {**WHY, "page": 1},
                          {**LETTER, "page": 2}]  # fmt: skip
    application_id = _checked(engine, "reviewed", fields=paged)
    with Session(engine) as session, session.begin():  # its second page had its own gate
        session.add(StateChange(user_id=1, offer_id=_get(engine, application_id).offer_id,
                                application_id=application_id, from_state="answers_checked",
                                to_state="form_captured", actor="form_capture"))  # fmt: skip
    [why, _] = [row.id for row in _rows(engine, application_id)]
    url = f"/api/applications/{application_id}"

    with _client(tmp_path, Chrome(), None) as client:
        _reopen(client, application_id)
        draft = client.get(f"{url}/draft").json()
        edited = client.post(f"{url}/draft/{why}", json={"decision": "edit", "text": FIXED})

    assert [answer["field_index"] for answer in draft["answers"]] == [2, 3]
    assert len(draft["cv_changes"]) == 1
    assert edited.status_code == 200


def test_a_plan_read_before_a_reopen_is_not_stored_over_the_plan_of_the_edit(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine, "drafted", fill_plan=None, fill_fields=None)
    [why, _] = [row.id for row in _rows(engine, application_id)]
    url = f"/api/applications/{application_id}"
    reopened: list[int] = []

    def clock() -> datetime:  # read while the first plan renders the letter: the candidate
        if armed.is_set() and not reopened:  # reopens, edits and checks the answers again
            reopened.append(_reopen(client, application_id))
            client.post(f"{url}/draft/{why}", json={"decision": "edit", "text": FIXED})
            reopened.append(client.post(f"{url}/answers-checked").status_code)
        return datetime.now(UTC)

    armed = threading.Event()
    with TestClient(_app(tmp_path, Chrome(), None, clock=clock),
                    base_url="http://127.0.0.1") as client:  # fmt: skip
        armed.set()
        first = client.post(f"{url}/answers-checked").status_code

    plan = _get(engine, application_id).fill_plan or []
    assert (first, reopened) == (204, [204, 204])
    assert {a["field"]: a["value"] for a in plan if a["kind"] == "fill"}[2] == FIXED
    assert _get(engine, application_id).fill_error is None  # the stale run recorded no failure


def test_a_plan_read_before_a_reopen_that_fails_records_no_failure_over_the_new_plan(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine, "drafted", fill_plan=None, fill_fields=None)
    [_, letter] = [row.id for row in _rows(engine, application_id)]
    with Session(engine) as session, session.begin():  # the letter read first is over one page
        session.get_one(DraftAnswer, letter).edited_text = "\n\n".join([SIX_YEARS * 8] * 30)
    url = f"/api/applications/{application_id}"
    reopened: list[int] = []

    def clock() -> datetime:  # read before the first plan renders its letter: the candidate
        if armed.is_set() and not reopened:  # reopens, shortens the letter, checks it again
            reopened.append(_reopen(client, application_id))
            client.post(f"{url}/draft/{letter}", json={"decision": "edit", "text": LETTER_TEXT})
            reopened.append(client.post(f"{url}/answers-checked").status_code)
        return datetime.now(UTC)

    armed = threading.Event()
    with TestClient(_app(tmp_path, Chrome(), None, clock=clock),
                    base_url="http://127.0.0.1") as client:  # fmt: skip
        armed.set()
        first = client.post(f"{url}/answers-checked").status_code

    application = _get(engine, application_id)
    assert (first, reopened) == (204, [204, 204])
    assert [a["value"] for a in application.fill_plan or [] if a["field"] == 3] == [
        "cover_letter"]  # fmt: skip
    assert application.fill_error is None  # the stale run's failure is not the new plan's
