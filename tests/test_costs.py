"""GET /api/costs: what applAI costs, from the trace of every agent run (agent_runs)."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_cv_tailoring import data_dir as data_dir  # type: ignore[import-not-found]  # fixture
from test_cv_tailoring import engine as engine  # type: ignore[import-not-found]  # fixture
from test_filling import _client  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

from applai.models import AgentRun, Application, Offer

HAIKU, OPUS = "claude-haiku-5-5", "claude-opus-5-5"


@pytest.fixture
def client(data_dir: Path, engine: Engine) -> Any:
    with _client(data_dir) as client:
        yield client


def _offer(session: Session, user_id: int = 1) -> Offer:
    offer = Offer(user_id=user_id, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                  title="Data engineer", company="Pivoine Analytics", state="triaged")  # fmt: skip
    session.add(offer)
    session.flush()
    return offer


def _run(
    session: Session, offer: Offer, agent: str, model: str, cost: float | None,
    outcome: str = "ok", application: Application | None = None, user_id: int = 1,
) -> None:  # fmt: skip
    session.add(AgentRun(user_id=user_id, offer_id=offer.id, agent=agent, model=model,
                         application_id=application.id if application else None,
                         started_at=datetime.now(UTC), duration_ms=1, cost_usd=cost,
                         input_tokens=None if cost is None else 1,
                         output_tokens=None if cost is None else 1, outcome=outcome))  # fmt: skip
    session.flush()


def _triaged(engine: Engine, runs: int, cost: float = 0.002) -> None:
    with Session(engine) as session, session.begin():
        for _ in range(runs):
            _run(session, _offer(session), "triage", HAIKU, cost)


def _prepared(engine: Engine, *drafts: float | None, state: str = "drafted") -> int:
    """An application whose drafting runs cost drafts, in order (None: a failed run)."""
    with Session(engine) as session, session.begin():
        offer = _offer(session)
        application = Application(user_id=1, offer_id=offer.id, state=state)
        session.add(application)
        session.flush()
        for cost in drafts:
            outcome = "ok" if cost is not None else "exit"
            _run(session, offer, "drafting", OPUS, cost, outcome, application)
        return application.id


def _costs(client: TestClient) -> dict[str, Any]:
    response = client.get("/api/costs")
    assert response.status_code == 200, response.text
    return response.json()


def test_ten_triages_and_two_drafted_applications_give_the_volumes_and_the_averages(
    engine: Engine, client: TestClient
):
    _triaged(engine, 10)
    _prepared(engine, 0.25)
    _prepared(engine, 0.25, state="sent")

    costs = _costs(client)

    assert costs["offers_read"] == 10
    assert costs["applications_prepared"] == 2
    assert costs["applications_sent"] == 1
    assert costs["total_cost_usd"] == pytest.approx(0.52)
    assert costs["cost_per_application_prepared"] == pytest.approx(0.26)
    assert costs["triage_cost_per_offer_read"] == pytest.approx(0.002)


def test_a_rewrite_counts_in_the_application_and_costs_what_it_cost(
    engine: Engine, client: TestClient
):
    _prepared(engine, 0.25, 0.08)

    costs = _costs(client)

    assert costs["applications_prepared"] == 1
    assert costs["cost_per_application_prepared"] == pytest.approx(0.33)
    assert costs["rewrites"] == 1
    assert costs["rewrites_per_application_prepared"] == pytest.approx(1.0)
    assert costs["rewrite_cost_usd"] == pytest.approx(0.08)
    assert costs["rewrite_cost_per_application_prepared"] == pytest.approx(0.08)


def test_a_failed_run_counts_for_nothing_and_a_running_one_is_left_out(
    engine: Engine, client: TestClient
):
    with Session(engine) as session, session.begin():
        offer = _offer(session)
        _run(session, offer, "triage", HAIKU, None, outcome="exit")
        _run(session, offer, "triage", HAIKU, None, outcome="running")
    _prepared(engine, None)

    costs = _costs(client)

    assert costs["offers_read"] == 0
    assert costs["applications_prepared"] == 0
    assert costs["rewrites"] == 0
    assert costs["total_cost_usd"] == 0
    assert costs["agents"] == []


def test_a_draft_that_failed_before_a_successful_one_is_not_a_rewrite(
    engine: Engine, client: TestClient
):
    _prepared(engine, None, 0.25)

    costs = _costs(client)

    assert costs["applications_prepared"] == 1
    assert costs["rewrites"] == 0
    assert costs["total_cost_usd"] == pytest.approx(0.25)


def test_a_refused_draft_costs_money_and_the_next_draft_is_a_rewrite(
    engine: Engine, client: TestClient
):
    with Session(engine) as session, session.begin():
        offer = _offer(session)
        application = Application(user_id=1, offer_id=offer.id, state="drafted")
        session.add(application)
        session.flush()
        _run(session, offer, "drafting", OPUS, 0.25, "invalid_citation", application)
        _run(session, offer, "drafting", OPUS, 0.25, "ok", application)

    costs = _costs(client)

    assert costs["applications_prepared"] == 1
    assert costs["rewrites"] == 1
    assert costs["total_cost_usd"] == pytest.approx(0.5)


def test_the_costs_are_listed_per_agent_and_model_most_expensive_first(
    engine: Engine, client: TestClient
):
    _triaged(engine, 3, cost=0.01)
    _prepared(engine, 0.25, 0.08)

    agents = _costs(client)["agents"]

    assert [(a["agent"], a["model"], a["runs"]) for a in agents] == [
        ("drafting", OPUS, 2), ("triage", HAIKU, 3)]  # fmt: skip
    assert [a["cost_usd"] for a in agents] == pytest.approx([0.33, 0.03])


def test_another_users_runs_are_not_counted(engine: Engine, client: TestClient):
    with Session(engine) as session, session.begin():
        _run(session, _offer(session, user_id=2), "triage", HAIKU, 0.5, user_id=2)

    assert _costs(client)["offers_read"] == 0


def test_with_no_run_at_all_every_number_is_zero(client: TestClient):
    assert _costs(client) == {
        "offers_read": 0, "applications_prepared": 0, "applications_sent": 0,
        "total_cost_usd": 0, "cost_per_application_prepared": 0,
        "triage_cost_per_offer_read": 0, "rewrites": 0,
        "rewrites_per_application_prepared": 0, "rewrite_cost_usd": 0,
        "rewrite_cost_per_application_prepared": 0, "agents": [],
    }  # fmt: skip
