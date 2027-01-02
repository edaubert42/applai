"""A company that accepts only so many applications shows its quota on each card, and refuses
Accept once it is used."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.models import AgentRun, Application, Label, Offer, StateChange, Triage
from applai.offers.quota import load_limits, quotas
from applai.watch.scan import Clock

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
LIMIT = "- company: Norvane\n  max: 3\n  days: 90\n"
CARD: dict[str, Any] = {
    "tags": {"contract": {"text": "CDI", "verdict": "+"}},
    "about": "Norvane répare des robots de quai.",
    "mission": ["Suivre les pannes"],
    "pros": ["CDI"],
    "cons": [],
}


@pytest.fixture
def app_clock() -> Clock:
    return lambda: NOW


def _ago(days: int) -> datetime:
    return (NOW - timedelta(days=days)).replace(tzinfo=None)


def _earlier(
    engine: Engine,
    slug: str,
    state: str | None,
    days_ago: int,
    company: str = "Norvane",
    notion_status: str | None = None,
    sent_days_ago: int | None = None,
) -> None:
    """An applAI application in state, which reached it (or was accepted) days_ago, or an
    old workflow offer with a Notion status, updated days_ago, sent sent_days_ago."""
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url=f"https://jobs.example.org/{slug}",
            title=f"Poste {slug}",
            company=company,
            state="accepted" if state else "new",
            origin="applai" if state else "old_workflow",
            notion_status=notion_status,
            notion_sent_on=None if sent_days_ago is None else _ago(sent_days_ago).date(),
            updated_at=_ago(days_ago),
        )
        session.add(offer)
        session.flush()
        if state is None:
            return
        application = Application(
            user_id=1, offer_id=offer.id, state=state, created_at=_ago(days_ago + 5)
        )
        session.add(application)
        session.flush()
        # Acceptance is when the application began; the date it became sent is its state change.
        session.add(
            StateChange(
                user_id=1,
                offer_id=offer.id,
                application_id=application.id,
                to_state=state,
                actor="candidate",
                changed_at=_ago(days_ago),
            )
        )
        if state != "sent":
            application.created_at = _ago(days_ago)


def _to_review(engine: Engine, company: str = "NORVANE") -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url="https://jobs.example.org/new-offer",
            title="Technicien de maintenance",
            company=company,
            state="triaged",
        )
        session.add(offer)
        session.flush()
        run = AgentRun(
            user_id=1,
            offer_id=offer.id,
            agent="triage",
            model="claude-haiku-5-5",
            started_at=datetime(2026, 11, 20, 9, 0),
            duration_ms=1200,
            outcome="ok",
        )
        session.add(run)
        session.flush()
        session.add(Triage(user_id=1, offer_id=offer.id, agent_run_id=run.id, score=80, **CARD))
        return offer.id


def _card(client: TestClient, view: str = "to_review") -> dict[str, Any]:
    [card] = client.get("/api/review", params={"view": view}).json()
    return card


def test_a_card_of_a_limited_company_gives_its_used_places(
    engine: Engine, client: TestClient, tmp_path: Path
):
    (tmp_path / "company_limits.yaml").write_text(LIMIT)
    _earlier(engine, "sent", "sent", 10)
    _to_review(engine)

    assert _card(client)["quota"] == {
        "company": "Norvane",
        "used": 1,
        "max": 3,
        "days": 90,
        "next_free": None,
    }


def test_a_send_past_the_window_is_not_counted_and_an_accepted_not_sent_is(
    engine: Engine, client: TestClient, tmp_path: Path
):
    (tmp_path / "company_limits.yaml").write_text(LIMIT)
    _earlier(engine, "old", "sent", 100)
    _earlier(engine, "waiting", "validated", 4)
    _earlier(engine, "dropped", "dropped", 3)
    _earlier(engine, "elsewhere", "sent", 3, company="Brightlake")
    _to_review(engine)

    assert _card(client)["quota"]["used"] == 1


def test_an_old_workflow_offer_with_an_applied_status_counts_by_its_update_date(
    engine: Engine, client: TestClient, tmp_path: Path
):
    (tmp_path / "company_limits.yaml").write_text(LIMIT)
    _earlier(engine, "applied", None, 20, notion_status="Candidature envoyée")
    _earlier(engine, "old-applied", None, 120, notion_status="Candidature envoyée")
    _earlier(engine, "to-apply", None, 2, notion_status="À postuler")
    _to_review(engine)

    assert _card(client)["quota"]["used"] == 1


def test_an_old_workflow_offer_counts_from_the_day_notion_says_it_was_sent(
    engine: Engine, client: TestClient, tmp_path: Path
):
    (tmp_path / "company_limits.yaml").write_text(LIMIT)
    _earlier(engine, "refused-lately", None, 2, notion_status="Refus", sent_days_ago=120)
    _earlier(engine, "applied", None, 2, notion_status="Candidature envoyée", sent_days_ago=20)
    _to_review(engine)

    assert _card(client)["quota"]["used"] == 1


def test_an_undone_refusal_does_not_restart_the_age_of_the_send(
    engine: Engine, client: TestClient, tmp_path: Path
):
    (tmp_path / "company_limits.yaml").write_text(LIMIT)
    _earlier(engine, "old", "sent", 100)
    with Session(engine) as session, session.begin():
        application = session.scalars(select(Application)).one()
        for from_state, to_state, days in (("sent", "refused", 50), ("refused", "sent", 2)):
            session.add(
                StateChange(
                    user_id=1,
                    offer_id=application.offer_id,
                    application_id=application.id,
                    from_state=from_state,
                    to_state=to_state,
                    actor="candidate",
                    changed_at=_ago(days),
                )
            )
    _to_review(engine)

    assert _card(client)["quota"]["used"] == 0


def test_a_full_quota_refuses_accept_with_the_next_free_date_and_later_still_works(
    engine: Engine, client: TestClient, tmp_path: Path
):
    (tmp_path / "company_limits.yaml").write_text(LIMIT)
    _earlier(engine, "a", "sent", 30)
    _earlier(engine, "b", "sent", 80)
    _earlier(engine, "c", "validated", 5)
    offer_id = _to_review(engine)
    full = {
        "company": "Norvane",
        "used": 3,
        "max": 3,
        "days": 90,
        "next_free": (_ago(80) + timedelta(days=90)).date().isoformat(),
    }
    assert _card(client)["quota"] == full

    refused = client.post(f"/api/offers/{offer_id}/decision", json={"decision": "interested"})

    assert refused.status_code == 409
    assert refused.json()["detail"] == full
    with Session(engine) as session:
        assert session.get_one(Offer, offer_id).state == "triaged"
        assert session.scalar(select(func.count(Label.id))) == 0
        assert (
            session.scalar(
                select(func.count(Application.id)).where(Application.offer_id == offer_id)
            )
            == 0
        )
    # A retry is refused the same way; nothing was recorded.
    assert (
        client.post(f"/api/offers/{offer_id}/decision", json={"decision": "interested"}).status_code
        == 409
    )
    later = client.post(f"/api/offers/{offer_id}/decision", json={"decision": "later"})
    assert later.status_code == 201
    with Session(engine) as session:
        assert session.get_one(Offer, offer_id).state == "later"


def test_a_decline_still_works_on_a_full_quota(engine: Engine, client: TestClient, tmp_path: Path):
    (tmp_path / "company_limits.yaml").write_text(LIMIT.replace("max: 3", "max: 1"))
    _earlier(engine, "a", "sent", 30)
    offer_id = _to_review(engine)

    response = client.post(
        f"/api/offers/{offer_id}/decision",
        json={"decision": "not_interested", "reasons": ["company"]},
    )

    assert response.status_code == 201


def test_accept_works_while_a_place_is_left(engine: Engine, client: TestClient, tmp_path: Path):
    (tmp_path / "company_limits.yaml").write_text(LIMIT)
    _earlier(engine, "a", "sent", 30)
    offer_id = _to_review(engine)

    response = client.post(f"/api/offers/{offer_id}/decision", json={"decision": "interested"})

    assert response.status_code == 201
    with Session(engine) as session:
        assert session.get_one(Offer, offer_id).state == "accepted"


def test_without_a_file_a_card_has_no_quota_and_accept_works(engine: Engine, client: TestClient):
    _earlier(engine, "a", "sent", 30)
    offer_id = _to_review(engine)

    assert _card(client)["quota"] is None
    response = client.post(f"/api/offers/{offer_id}/decision", json={"decision": "interested"})
    assert response.status_code == 201


def test_a_card_of_another_company_has_no_quota(engine: Engine, client: TestClient, tmp_path: Path):
    (tmp_path / "company_limits.yaml").write_text(LIMIT)
    _earlier(engine, "a", "sent", 30)
    _to_review(engine, company="Norvane Labs")

    assert _card(client)["quota"] is None


@pytest.mark.parametrize(
    "content",
    [
        "- company: Norvane\n  max: 0\n  days: 90\n",
        "- company: Norvane\n  max: 3\n",
        "- company: Norvane\n  max: 3\n  days: 90\n  extra: 1\n",
        "company: Norvane\n",
        "- company: [",
    ],
)
def test_an_invalid_file_is_an_error_naming_it_and_accept_is_refused(
    engine: Engine, client: TestClient, tmp_path: Path, content: str
):
    (tmp_path / "company_limits.yaml").write_text(content)
    offer_id = _to_review(engine)

    listing = client.get("/api/review", params={"view": "to_review"})
    accept = client.post(f"/api/offers/{offer_id}/decision", json={"decision": "interested"})

    for response in (listing, accept):
        assert response.status_code == 500
        assert "company_limits.yaml" in response.json()["detail"]
    with Session(engine) as session:
        assert session.get_one(Offer, offer_id).state == "triaged"


def test_a_slot_frees_when_the_count_drops_below_the_maximum(
    engine: Engine, client: TestClient, tmp_path: Path
):
    (tmp_path / "company_limits.yaml").write_text(LIMIT.replace("max: 3", "max: 1"))
    _earlier(engine, "a", "sent", 60)
    _earlier(engine, "b", "sent", 20)
    _to_review(engine)

    quota = _card(client)["quota"]

    assert quota["used"] == 2
    assert quota["next_free"] == (_ago(20) + timedelta(days=90)).date().isoformat()


def test_an_application_counts_on_every_limit_that_shares_its_company_s_name(
    engine: Engine, client: TestClient, tmp_path: Path
):
    (tmp_path / "company_limits.yaml").write_text(
        f"{LIMIT}- company: Brightlake (Norvane)\n  max: 1\n  days: 90\n"
    )
    _earlier(engine, "sent", "sent", 10)
    _to_review(engine, "Brightlake")

    quota = _card(client)["quota"]

    assert (quota["company"], quota["used"]) == ("Brightlake (Norvane)", 1)
    assert quota["next_free"] is not None  # full: Accept is refused


def test_a_company_two_limits_name_follows_the_first_of_the_file(engine: Engine, tmp_path: Path):
    # Several pairs: which name of a set comes first changes from one process to the next.
    pairs = [(f"Norvane {n}", f"Brightlake {n}") for n in "abcdefgh"]
    (tmp_path / "company_limits.yaml").write_text(
        "".join(f"- {{company: {name}, max: 3, days: 90}}\n" for pair in pairs for name in pair)
    )
    companies = [f"{second} ({first})" for first, second in pairs]

    with Session(engine) as session:
        found = quotas(session, 1, load_limits(tmp_path), (), _ago(0), companies)

    assert [found[company].company for company in companies] == [first for first, _ in pairs]
