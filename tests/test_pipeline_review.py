"""Review ends without naming what follows it: its caller hands in fast apply's form gate, run in
the transaction that moves the application to reviewed (ADR 0012, 0018). Real SQLite, migrations,
profile and app; the models are mocked."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest
from chrome_filling import filled_in_chrome
from drafted_copilot import agents_run
from fake_microsoft import mailbox_watch
from fast_apply_forms import (
    CLEAN,
    FIELDS,
    FILLED,
    PLAN,
    application_of,
    fast_apply_client,
    fast_applying,
    moves,
)
from pivoine_filling import NOON
from pivoine_filling import data_dir as data_dir  # fixture
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from applai.agents import AgentError, AgentRunner, FailureKind, FakeBackend
from applai.control import supervisor
from applai.demo import demo_fill
from applai.form import review_form
from applai.pipeline.review import review_form as review_through_the_pipeline
from applai.pipeline.review import review_in_background
from applai.profile import load_profile

# The database refuses a send authorized: only the form gate authorizes one in Review's transaction.
REFUSE_AUTHORIZED = """
CREATE TRIGGER refuse_authorized BEFORE UPDATE OF send_authorized_at ON applications
WHEN NEW.send_authorized_at IS NOT NULL BEGIN SELECT RAISE(ABORT, 'refused'); END
"""
GATE_PASSED = [
    ("filled", "reviewed", "review"),
    ("reviewed", "form_checked", "fast_apply"),
    ("form_checked", "validated", "fast_apply"),
]


def _filled(engine: Engine) -> int:
    """A clean fast-apply application, filled: the form gate would pass it."""
    return fast_applying(engine, "filled", form_fields=FIELDS, filled_fields=FILLED, fill_plan=PLAN)


def test_review_with_nothing_handed_in_moves_to_reviewed_and_authorizes_nothing(
    data_dir: Path, engine: Engine
):
    application_id = _filled(engine)
    runner = AgentRunner(FakeBackend([CLEAN]))

    review_form.review_form(
        runner, engine, data_dir, application_id, load_profile(data_dir), lambda: NOON
    )

    application = application_of(engine, application_id)
    assert (application.state, application.send_authorized_at) == ("reviewed", None)
    assert (application.fast_apply_stopped, application.review_problems) == (None, [])
    assert moves(engine, application_id) == [("filled", "reviewed", "review")]


def test_a_form_gate_that_raises_keeps_its_error_authorizes_nothing_and_a_retry_reviews_once(
    data_dir: Path, engine: Engine
):
    application_id = _filled(engine)
    with engine.begin() as connection:
        connection.execute(text(REFUSE_AUTHORIZED))
    runner = AgentRunner(FakeBackend([CLEAN]))
    profile, watch = load_profile(data_dir), mailbox_watch(data_dir, runner)

    with pytest.raises(IntegrityError, match="refused"):
        review_through_the_pipeline(
            runner, engine, data_dir, application_id, profile, lambda: NOON, watch
        )

    application = application_of(engine, application_id)
    assert (application.state, application.review_error) == ("filled", "IntegrityError")
    assert (application.send_authorized_at, application.review_problems) == (None, None)
    assert moves(engine, application_id) == []

    with engine.begin() as connection:
        connection.execute(text("DROP TRIGGER refuse_authorized"))
    with fast_apply_client(data_dir, CLEAN) as client:  # the candidate's Retry
        assert client.post(f"/api/applications/{application_id}/review").status_code == 202

    assert moves(engine, application_id) == GATE_PASSED
    application = application_of(engine, application_id)
    assert application.review_error is None
    assert application.send_authorized_at == NOON.replace(tzinfo=None)
    assert agents_run(engine, application_id) == [
        "review",
        "review",
    ]  # the failed one and the retry


def test_after_the_form_filler_fills_in_chrome_review_passes_the_form_gate(
    data_dir: Path, engine: Engine
):
    application_id = fast_applying(engine, "answers_checked", form_fields=FIELDS, fill_plan=PLAN)

    filled_in_chrome(engine, data_dir, application_id, FILLED, CLEAN)

    assert moves(engine, application_id)[-3:] == GATE_PASSED
    assert application_of(engine, application_id).send_authorized_at is not None


def test_after_the_demo_replays_a_fill_review_passes_the_form_gate(
    data_dir: Path, engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    application_id = fast_applying(engine, "answers_checked", form_fields=FIELDS, fill_plan=PLAN)
    recorded = tmp_path / demo_fill.fill_key(PLAN)
    states = [
        {"field": f["field"], "file": "CV_Jeanne_Dupont.pdf"} if "file" in f else f for f in FILLED
    ]
    recorded.with_suffix(".json").write_text(json.dumps(states))
    recorded.with_suffix(".png").write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(demo_fill, "FILLS", tmp_path)
    runner = AgentRunner(FakeBackend([CLEAN]))

    review = partial(review_in_background, watch=mailbox_watch(data_dir, runner))
    demo_fill.replay_fill(engine, data_dir, runner, application_id, lambda: NOON, review)

    assert moves(engine, application_id)[-3:] == GATE_PASSED
    assert application_of(engine, application_id).send_authorized_at is not None


def _by_the_candidate(engine: Engine, data_dir: Path, application_id: int) -> None:
    with fast_apply_client(data_dir, CLEAN) as client:
        assert client.post(f"/api/applications/{application_id}/review").status_code == 202


def _by_the_supervisor(engine: Engine, data_dir: Path, application_id: int) -> None:
    runner = AgentRunner(FakeBackend([CLEAN]))
    review = partial(review_in_background, watch=mailbox_watch(data_dir, runner))
    later = datetime.now(UTC) + timedelta(minutes=3)
    supervisor.tick(engine, data_dir, runner, lambda: later, review)


@pytest.mark.parametrize("retry", [_by_the_candidate, _by_the_supervisor])
def test_a_retried_review_still_passes_the_form_gate(
    data_dir: Path, engine: Engine, retry: Callable[[Engine, Path, int], None]
):
    application_id = _filled(engine)
    failed = AgentRunner(FakeBackend([AgentError("review", FailureKind.UNKNOWN)]))
    review_in_background(engine, data_dir, failed, application_id, lambda: NOON)
    assert application_of(engine, application_id).review_error == "agent review failed: unknown"

    retry(engine, data_dir, application_id)

    assert moves(engine, application_id) == GATE_PASSED
    application = application_of(engine, application_id)
    assert (application.review_error, application.fast_apply_stopped) == (None, None)
    assert application.send_authorized_at is not None
