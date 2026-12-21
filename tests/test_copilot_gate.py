"""Copilot passes the answers gate of an application it took on its own, with actor copilot and
no label, then filling starts (ADR 0014); Review after its fill is test_copilot_review's.
Real SQLite, migrations and app; the models are mocked, the hook is real."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from chrome_filling import filled_in_chrome, opens_its_tab
from chrome_reading import Chrome, chrome_app
from cv_tailoring import BULLETS, cv_change, tailored_cv
from drafted_copilot import DRAFTED, FLAGGED, agents_run, copilot_application, drafted_application
from fast_apply_forms import FILLED, SUPPORTED, application_of, fast_apply_client, moves, result
from fast_apply_forms import cv_dir as cv_dir  # fixture
from fastapi.testclient import TestClient
from pivoine_filling import ANSWER, EXTENSION, IDENTITY, NOON, QUESTION
from pivoine_filling import data_dir as data_dir  # fixture
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.apply import copilot
from applai.models import Application, CvChange, DraftAnswer, Label, Offer, StateChange
from applai.pipeline.drafting import draft_application
from applai.profile import load_profile

ADDRESS = "http://127.0.0.1:9"


def _fill_result(error: str | None = None) -> AgentResult:
    fields = [{"value": None, "file": None, "unfilled": None, **f} for f in FILLED]
    usage = Usage(model="claude-sonnet-5-5", duration_ms=1, cost_usd=0.01)
    output = {"fields": [] if error else fields, "error": error, "unread_fields": []}
    return AgentResult(output=output, usage=usage)


def test_a_drafted_copilot_application_passes_its_answers_gate_and_filling_starts(
    data_dir: Path, engine: Engine
):
    application_id = drafted_application(engine, data_dir, DRAFTED, FLAGGED)

    assert moves(engine, application_id) == [
        ("form_captured", "drafted", "drafting"), ("drafted", "answers_checked", "copilot"),
    ]  # fmt: skip
    with Session(engine) as session:
        answers = session.scalars(select(DraftAnswer).order_by(DraftAnswer.field_index)).all()
        assert [(a.field_index, a.status) for a in answers] == [(6, "accepted"), (7, "missing")]
        assert answers[0].judge_issues  # the judge's warning, ignored
        assert session.scalars(select(Label)).all() == []
    application = application_of(engine, application_id)
    assert (application.fill_error, application.draft_error) == (None, None)
    planned = {action["field"]: action for action in application.fill_plan or []}
    assert planned[6]["value"] == ANSWER
    assert 7 not in planned  # the missing answer's field is left blank


def test_copilot_accepts_the_pending_cv_changes_at_its_answers_gate(cv_dir: tuple[Path, Engine]):
    directory, engine = cv_dir
    tailored = tailored_cv(cv_change("reorder", BULLETS, order=[2, 0, 1]), photo="without")
    application_id = copilot_application(
        engine, copilot_at=None
    )  # Drafting tailors it: changes pending
    runner = AgentRunner(FakeBackend([DRAFTED, SUPPORTED, tailored]))
    draft_application(runner, engine, application_id, load_profile(directory), directory)

    with Session(engine) as session, session.begin():  # a click takes it over at its gate
        application = session.get_one(Application, application_id)
        application.copilot_at = datetime(2026, 12, 7, 9, 0)
        assert copilot.pass_answers_gate(session, application)

    assert moves(engine, application_id)[-1] == ("drafted", "answers_checked", "copilot")
    with Session(engine) as session:
        assert session.scalars(select(CvChange.status)).all() == ["accepted"]
        assert session.scalars(select(Label)).all() == []


def test_a_later_pages_answers_gate_of_a_copilot_application_is_passed_as_the_first(
    data_dir: Path, engine: Engine
):
    paged = [*({**field, "page": 1} for field in IDENTITY), {**QUESTION, "page": 2}]
    application_id = copilot_application(engine, form_fields=paged)
    offer_id = application_of(engine, application_id).offer_id
    with Session(engine) as session, session.begin():  # its page 2 asks what the gate did not
        session.add(StateChange(user_id=1, offer_id=offer_id, application_id=application_id,
                                from_state="answers_checked", to_state="form_captured",
                                actor="form_capture"))  # fmt: skip
    runner = AgentRunner(FakeBackend([result({"answers": {"6": [{"text": ANSWER,
                                                                   "facts": ["F3"]}]}}),
                                      SUPPORTED]))  # fmt: skip
    draft_application(runner, engine, application_id, load_profile(data_dir), data_dir)

    assert moves(engine, application_id)[1:3] == [
        ("form_captured", "drafted", "drafting"), ("drafted", "answers_checked", "copilot"),
    ]  # fmt: skip


def test_a_failed_fill_of_a_copilot_application_is_kept_below_filled_and_a_retry_fills_once(
    data_dir: Path, engine: Engine
):
    application_id = drafted_application(engine, data_dir, DRAFTED, SUPPORTED)
    runs = iter([None, opens_its_tab(engine)])  # the first run reaches no browser

    def during(settings: Path) -> None:
        if (run := next(runs)) is not None:
            run(settings)

    backend = Chrome(_fill_result("chrome_not_connected"), _fill_result(), during=during)
    clock: Callable[[], datetime] = lambda: NOON  # noqa: E731
    with TestClient(
        chrome_app(data_dir, backend, ADDRESS, clock), base_url="http://127.0.0.1"
    ) as client:
        client.get("/api/browser/locks", headers=EXTENSION)
        failed = application_of(engine, application_id)
        client.get("/api/browser/locks", headers=EXTENSION)  # a failure is never run again alone
        runs_after_failure = len(backend.hooks)
        retried = client.post(f"/api/applications/{application_id}/fill").status_code
        client.get("/api/browser/locks", headers=EXTENSION)
        client.get("/api/browser/locks", headers=EXTENSION)  # filled: nothing runs again
        row = next(r for r in client.get("/api/applications").json()["in_progress"]
                   if r["id"] == application_id)  # fmt: skip

    assert (failed.state, failed.fill_error) == ("answers_checked", "fill_agent_chrome")
    assert (runs_after_failure, retried, len(backend.hooks)) == (1, 202, 2)
    application = application_of(engine, application_id)
    assert (application.state, application.fill_error) == ("filled", None)
    assert row["state"] == "filled"
    assert moves(engine, application_id).count(("answers_checked", "filled", "filling")) == 1
    assert agents_run(engine, application_id)[-3:] == ["form_filler", "form_filler", "review"]


def test_a_non_copilot_applications_answers_gate_waits_for_the_candidate_and_review_runs(
    data_dir: Path, engine: Engine
):
    application_id = copilot_application(engine, copilot_at=None, copilot_tab_id=None,
                              copilot_language=None, copilot_photo=None)  # fmt: skip
    draft_application(AgentRunner(FakeBackend([DRAFTED, SUPPORTED])), engine, application_id,
                      load_profile(data_dir), data_dir)  # fmt: skip
    drafted = application_of(engine, application_id)
    with fast_apply_client(
        data_dir
    ) as client:  # the candidate writes the missing answer, accepts the other
        answers = client.get(f"/api/applications/{application_id}/draft").json()["answers"]
        for answer, text in zip(answers, [None, "Un poste en CDI."], strict=True):
            decision = {"decision": "edit", "text": text} if text else {"decision": "accept"}
            assert client.post(f"/api/applications/{application_id}/draft/{answer['id']}",
                               json=decision).status_code == 200  # fmt: skip
        checked = client.post(f"/api/applications/{application_id}/answers-checked")
    filled_in_chrome(engine, data_dir, application_id, FILLED, result({"problems": []}))

    assert drafted.state == "drafted"
    assert checked.status_code == 204, checked.text
    assert moves(engine, application_id) == [
        ("form_captured", "drafted", "drafting"), ("drafted", "answers_checked", "candidate"),
        ("answers_checked", "filled", "filling"), ("filled", "reviewed", "review"),
    ]  # fmt: skip
    assert agents_run(engine, application_id)[-1] == "review"


def test_a_click_on_an_application_already_drafted_passes_its_answers_gate_once(
    data_dir: Path, engine: Engine
):
    application_id = copilot_application(engine, copilot_at=None, copilot_tab_id=None,
                              copilot_language=None, copilot_photo=None)  # fmt: skip
    draft_application(AgentRunner(FakeBackend([DRAFTED, FLAGGED])), engine, application_id,
                      load_profile(data_dir), data_dir)  # fmt: skip
    with Session(engine) as session:
        url = session.scalars(select(Offer.url)).one()
    click = {"url": url, "html": "<html></html>", "tab_id": 7, "language": "fr", "photo": "auto"}

    with fast_apply_client(data_dir) as client:
        first = client.post("/api/browser/copilot", json=click, headers=EXTENSION)
        again = client.post("/api/browser/copilot", json=click, headers=EXTENSION)

    assert (first.status_code, again.status_code) == (202, 202)
    assert moves(engine, application_id) == [
        ("form_captured", "drafted", "drafting"), ("drafted", "answers_checked", "copilot"),
    ]  # fmt: skip
    application = application_of(engine, application_id)
    assert application.copilot_at is not None
    assert 6 in {action["field"] for action in application.fill_plan or []}
    assert application.fill_error is None
