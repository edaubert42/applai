"""Fictional history seeded at the start of the demo (issue #386)."""

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai import orchestrator
from applai.database import open_database
from applai.demo import demo, demo_history
from applai.form import validation
from applai.models import AgentRun, Application, DraftAnswer, Label, Offer, StateChange, Triage
from applai.offers import review
from applai.texts import correct
from applai.trace import application_trace


def test_every_history_label_and_state_change_goes_through_gates_and_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    engine = open_database(db_dir, tmp_path / "bak")
    try:
        moves, gate_labels = 0, 0
        real_move = orchestrator.move

        def spy_move(*args: Any, **kwargs: Any) -> StateChange:
            nonlocal moves
            change = real_move(*args, **kwargs)
            moves += 1 + int(change.to_state == "accepted")
            return change

        for mod in (orchestrator, review, correct, validation, demo_history):
            monkeypatch.setattr(mod, "move", spy_move)
        for mod, name in (
            (review, "decide"), (correct, "decide"), (validation, "check_form"),
            (validation, "validate_application"), (validation, "mark_sent"),
            (validation, "drop_application"),
        ):  # fmt: skip
            real = getattr(mod, name)

            def spy(*args: Any, _real: Any = real, **kwargs: Any) -> Any:
                nonlocal gate_labels
                gate_labels += 1
                return _real(*args, **kwargs)

            monkeypatch.setattr(mod, name, spy)

        demo_history.seed_history(engine)

        with Session(engine) as session:
            assert len(session.scalars(select(StateChange)).all()) == moves > 0
            assert len(session.scalars(select(Label)).all()) == gate_labels > 0
            assert session.scalars(select(AgentRun)).all() == []
            assert session.scalars(select(Triage)).all() == []
            answers = session.scalars(select(DraftAnswer)).all()
            assert answers and all(a.agent_run_id is None for a in answers)
            sent = session.scalars(select(Application).where(Application.state == "sent")).first()
            assert sent is not None
            tr = application_trace(engine, 1, sent.id)
            assert [s.to_state for s in tr.steps if s.kind == "gate"] == [
                "accepted", "answers_checked", "form_checked", "validated", "sent",
            ]  # fmt: skip
            assert [s for s in tr.steps if s.kind == "run"] == [] and tr.total_cost_usd == 0.0
    finally:
        engine.dispose()


def test_demo_starts_with_control_statuses_why_and_past_apps_below_demo(tmp_path: Path):
    (tmp_path / "db").mkdir()
    app, failures = demo.demo_app(tmp_path / "db", tmp_path / "bak")
    assert failures == []
    with TestClient(app, base_url="http://127.0.0.1") as client:
        control = client.get("/api/control").json()
        levels = {item["level"]: item["status"] for item in control["levels"]}
        assert levels == {
            "offer": "autonomy", "answers": "you_check", "form": "not_enough",
            "application": "not_enough",
        }  # fmt: skip
        assert control["decline_reasons"][0]["reason"] == "salary"
        assert len(control["decline_reasons"]) == 3 and len(control["answer_changes"]) == 3
        assert any(c["after"] is None for c in control["answer_changes"])

        to_review = client.get("/api/review", params={"view": "to_review"}).json()
        assert to_review and all(card["score"] is not None for card in to_review)

        board = client.get("/api/applications").json()
        assert len(board["sent"]) > 1 and len(board["dropped"]) > 1
        assert "/demo/history/" not in board["sent"][0]["url"]
        assert "/demo/history/" not in board["dropped"][0]["url"]
        assert all("/demo/history/" in r["url"] for r in board["sent"][1:] + board["dropped"][1:])
        sent_dates = [datetime.fromisoformat(r["changed_at"]) for r in board["sent"]]
        assert sent_dates[0] > max(sent_dates[1:])


@pytest.mark.parametrize("content", [
    "offers: [",
    "offers: []",
    "offers: [{date: 2026-02-02, title: Data, company: Acanthe, decision: not_interested}]",
    "offers: [{date: 2026-02-02, title: Data, company: Acanthe, decision: interested}]",
    "offers: [{date: 2026-02-02, title: Data, company: Acanthe, decision: not_interested,"
    " reasons: [salary], screened_rule: title}]",
    "offers: [{date: 2026-02-02, title: Data, company: Acanthe, decision: interested,"
    " application: {outcome: sent, answers: [{label: Q, drafted: Meme., edited: Meme.}]}}]",
], ids=["bad-yaml", "empty", "no-reason", "no-app", "screened-decline", "noop-edit"])  # fmt: skip
def test_invalid_history_fails_cleanly_without_writing_and_retry_is_safe(
    tmp_path: Path, content: str
):
    bad = tmp_path / "history.yaml"
    bad.write_text(content, encoding="utf-8")
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    engine = open_database(db_dir, tmp_path / "bak")
    try:
        with pytest.raises(demo_history.DemoHistoryError, match=r"history\.yaml"):
            demo_history.seed_history(engine, bad)
        with Session(engine) as session:
            assert not session.scalars(select(Offer)).all()
            assert not session.scalars(select(Label)).all()
            assert not session.scalars(select(StateChange)).all()
        demo_history.seed_history(engine)
        with Session(engine) as session:
            assert len(session.scalars(select(Offer)).all()) > 0
    finally:
        engine.dispose()
