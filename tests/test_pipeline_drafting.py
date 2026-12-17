"""Drafting ends without naming what follows it: its caller hands in the answers gates and plans
the fill (ADR 0018). Real SQLite, migrations and profile; the models are mocked."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_copilot_gate import (  # type: ignore[import-not-found]
    DRAFTED,
    FLAGGED,
    _agents,  # pyright: ignore[reportPrivateUsage]
    _copilot,  # pyright: ignore[reportPrivateUsage]
)
from test_fast_apply_gates import _client, _get, _moves  # type: ignore[import-not-found]
from test_filling import data_dir as data_dir  # fixture
from test_filling import engine as engine  # fixture

from applai.agents import AgentError, AgentRunner, FailureKind, FakeBackend
from applai.control import supervisor
from applai.models import DraftAnswer
from applai.pipeline.drafting import draft_application, draft_in_background
from applai.profile import load_profile
from applai.texts import drafting

# The database refuses an answer accepted: only a gate accepts one in Drafting's transaction.
REFUSE_ACCEPTED = """
CREATE TRIGGER refuse_accepted BEFORE UPDATE OF status ON draft_answers
WHEN NEW.status = 'accepted' BEGIN SELECT RAISE(ABORT, 'refused'); END
"""


def _answers(engine: Engine, application_id: int) -> list[tuple[int, str]]:
    with Session(engine) as session:
        query = select(DraftAnswer).where(DraftAnswer.application_id == application_id)
        return [(a.field_index, a.status) for a in session.scalars(query.order_by(DraftAnswer.id))]


def test_drafting_with_nothing_handed_in_moves_to_drafted_and_starts_nothing(
    data_dir: Path, engine: Engine
):
    application_id = _copilot(engine)  # copilot's gate would pass it
    runner = AgentRunner(FakeBackend([DRAFTED, FLAGGED]))

    drafting.draft_application(runner, engine, application_id, load_profile(data_dir), data_dir)

    assert _moves(engine, application_id) == [("form_captured", "drafted", "drafting")]
    assert _answers(engine, application_id) == [(6, "pending"), (7, "missing")]
    application = _get(engine, application_id)
    assert (application.fill_plan, application.fill_error) == (None, None)


def test_a_gate_that_raises_keeps_its_error_stores_nothing_and_a_retry_drafts_once(
    data_dir: Path, engine: Engine
):
    application_id = _copilot(engine)
    with engine.begin() as connection:
        connection.execute(text(REFUSE_ACCEPTED))
    runner = AgentRunner(FakeBackend([DRAFTED, FLAGGED, DRAFTED, FLAGGED]))
    profile = load_profile(data_dir)

    with pytest.raises(IntegrityError, match="refused"):
        draft_application(runner, engine, application_id, profile, data_dir)

    application = _get(engine, application_id)
    assert (application.state, application.draft_error) == ("form_captured", "IntegrityError")
    assert application.fill_plan is None
    assert _answers(engine, application_id) == []
    assert _moves(engine, application_id) == []

    with engine.begin() as connection:
        connection.execute(text("DROP TRIGGER refuse_accepted"))
    draft_application(runner, engine, application_id, profile, data_dir)

    assert _moves(engine, application_id) == [
        ("form_captured", "drafted", "drafting"), ("drafted", "answers_checked", "copilot"),
    ]  # fmt: skip
    assert _answers(engine, application_id) == [(6, "accepted"), (7, "missing")]
    application = _get(engine, application_id)
    assert application.draft_error is None
    assert application.fill_plan is not None
    assert _agents(engine, application_id).count("drafting") == 2  # the failed draft and the retry


def _by_the_candidate(engine: Engine, data_dir: Path, application_id: int) -> None:
    with _client(data_dir, DRAFTED, FLAGGED) as client:
        assert client.post(f"/api/applications/{application_id}/draft").status_code == 202


def _by_the_supervisor(engine: Engine, data_dir: Path, application_id: int) -> None:
    runner = AgentRunner(FakeBackend([DRAFTED, FLAGGED]))
    supervisor.tick(engine, data_dir, runner, lambda: datetime.now(UTC) + timedelta(minutes=3))


@pytest.mark.parametrize("retry", [_by_the_candidate, _by_the_supervisor])
def test_a_retried_drafting_still_passes_the_gate_and_plans_the_fill(
    data_dir: Path, engine: Engine, retry: Callable[[Engine, Path, int], None]
):
    application_id = _copilot(engine)
    failed = AgentRunner(FakeBackend([AgentError("drafting", FailureKind.UNKNOWN)]))
    draft_in_background(engine, data_dir, failed, application_id)
    assert _get(engine, application_id).draft_error == "agent drafting failed: unknown"

    retry(engine, data_dir, application_id)

    assert _moves(engine, application_id) == [
        ("form_captured", "drafted", "drafting"), ("drafted", "answers_checked", "copilot"),
    ]  # fmt: skip
    assert _get(engine, application_id).fill_plan is not None
