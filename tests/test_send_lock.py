# pyright: reportPrivateUsage=false
"""The send lock on a filling agent's tab (ADR 0011): applAI tracks each agent's tab and whether
the extension locked it, records lock failures, and lifts the lock at final validation."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from helpers import offline_client
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.chrome.send_lock import ReaderTab
from applai.models import Application, Offer
from applai.watch.scan import Watch

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
ASKED = NOON.replace(tzinfo=None) - timedelta(minutes=5)  # a fill again
BEFORE = ASKED - timedelta(minutes=5)
FORM = "https://jobs.example.org/brindille-logistique/chef-de-quai/apply"
# Listed with each lock: where a « Postuler » link may open the form in its tab (lock.js)
HOSTS = {"allowed_hosts": ["jobs.example.org"]}
EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
TAB, NEXT_TAB = 102, 205


@pytest.fixture
def data_dir(candidate_dir: Path) -> Path:
    return candidate_dir


@pytest.fixture
def client(tmp_path: Path, engine: Engine) -> Iterator[TestClient]:
    app = create_app(tmp_path, frontend_dir=tmp_path / "none", clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1", headers=EXTENSION) as test_client:
        yield test_client


def _app(engine: Engine, state: str, **columns: Any) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1, url=f"https://jobs.example.org/brindille-logistique/{uuid4()}",
            title="Chef de quai", company="Brindille Logistique", state="accepted",
        )  # fmt: skip
        session.add(offer)
        session.flush()
        columns.setdefault("review_problems", [])
        app = Application(user_id=1, offer_id=offer.id, state=state, form_url=FORM, **columns)
        session.add(app)
        session.flush()
        return app.id


def _stored(engine: Engine, app_id: int) -> tuple[str, str | None]:
    with Session(engine) as session:
        app = session.get_one(Application, app_id)
        return app.state, app.fill_error


def _lock(client: TestClient, app_id: int, tab: int = TAB, then: str = "") -> int:
    return client.post(f"/api/browser/locks/{app_id}{then}", json={"tab_id": tab}).status_code


def test_applai_lists_the_tab_the_hook_posts_as_locked_and_whether_it_is_set(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "answers_checked")
    _app(engine, "answers_checked")  # an application with no agent's tab is not listed

    assert _lock(client, app_id) == 204
    pending = client.get("/api/browser/locks").json()
    assert client.get(f"/api/browser/locks/{app_id}").json() == {"status": "pending", "tab_id": TAB}
    assert _lock(client, app_id, then="/set") == 204

    assert pending == [{"application_id": app_id, "tab_id": TAB, "set": False, **HOSTS}]
    assert client.get("/api/browser/locks").json() == [
        {"application_id": app_id, "tab_id": TAB, "set": True, **HOSTS}
    ]
    assert client.get(f"/api/browser/locks/{app_id}").json() == {"status": "set", "tab_id": TAB}


def test_final_validation_lifts_the_lock_and_the_send_authorization_is_served_to_send(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "reviewed")
    assert _lock(client, app_id) == 204
    assert _lock(client, app_id, then="/set") == 204

    done = client.post(  # from applAI's own page
        f"/api/applications/{app_id}/validate-and-authorize",
        json={"state": "reviewed"},
        headers={"Origin": "http://127.0.0.1"},
    )

    assert done.status_code == 204
    assert client.get("/api/browser/locks").json() == []
    assert client.get(f"/api/browser/locks/{app_id}").json()["status"] == "lifted"
    assert client.get("/api/browser/sends").json() == [
        {"application_id": app_id, "url": FORM, "tab_id": TAB, "labels": []}
    ]
    assert _lock(client, app_id) == 409  # a lifted application's agent takes no lock again


def _authorize(client: TestClient, app_id: int, state: str) -> int:
    return client.post(  # from applAI's own page
        f"/api/applications/{app_id}/validate-and-authorize",
        json={"state": state},
        headers={"Origin": "http://127.0.0.1"},
    ).status_code


def test_a_form_filled_again_is_sent_in_its_last_agents_tab_not_in_the_one_before(
    engine: Engine, client: TestClient
):
    """The first fill's tab may still be open, with answers the candidate changed since."""
    app_id = _app(engine, "reviewed")
    for tab in (TAB, NEXT_TAB):
        assert [_lock(client, app_id, tab), _lock(client, app_id, tab, "/set")] == [204, 204]

    assert _authorize(client, app_id, "reviewed") == 204

    assert [s["tab_id"] for s in client.get("/api/browser/sends").json()] == [NEXT_TAB]
    lifted = {"status": "lifted", "tab_id": NEXT_TAB}  # both are: the panel tells them apart
    assert client.get(f"/api/browser/locks/{app_id}").json() == lifted


def test_a_lock_says_which_tab_an_agent_works_in_now(tmp_path: Path, engine: Engine):
    """Which the side panel tells the candidate, in each tab of the application."""
    with offline_client() as http:
        watch = Watch(http=http, runner=AgentRunner(FakeBackend([])), ms_client_id=None)
        app = create_app(tmp_path, frontend_dir=tmp_path / "none", watch=watch, clock=lambda: NOON)
        with TestClient(app, base_url="http://127.0.0.1", headers=EXTENSION) as client:
            first = _app(engine, "answers_checked", lock_tab=TAB, lock_set_at=BEFORE)
            again = _app(engine, "reviewed", lock_tab=TAB, lock_set_at=BEFORE, fill_again_at=ASKED)
            read = _app(engine, "reviewed", lock_tab=TAB, lock_set_at=BEFORE)

            def lock(app_id: int) -> tuple[int | None, bool]:
                now = client.get(f"/api/browser/locks/{app_id}").json()
                return now["tab_id"], now.get("working", False)

            idle = [lock(first), lock(again), lock(read)]
            with watch.runner._observed("form_filler", first):
                filling = lock(first)
            with watch.runner._observed("form_filler", again):
                before = lock(again)  # its agent has not opened its own tab yet
                _lock(client, again, NEXT_TAB)
                pending = lock(again)
                _lock(client, again, NEXT_TAB, "/set")
                refilling = lock(again)
            app.state.reader_tabs[read] = ReaderTab()  # its hook has posted no tab yet
            opening = lock(read)
            _lock(client, read, NEXT_TAB)
            reading = lock(read)

    assert idle == [(TAB, False)] * 3
    assert (filling, before) == ((TAB, True), (TAB, False))
    assert (pending, refilling) == ((NEXT_TAB, True), (NEXT_TAB, True))
    assert (opening, reading) == ((None, True), (NEXT_TAB, True))


def test_a_send_that_failed_is_authorized_again_for_the_same_tab(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "reviewed")
    assert [_lock(client, app_id), _authorize(client, app_id, "reviewed")] == [204, 204]
    failed = client.post(f"/api/browser/sends/{app_id}/failure", json={"reason": "no_button"})
    assert (failed.status_code, client.get("/api/browser/sends").json()) == (204, [])

    assert _authorize(client, app_id, "validated") == 204

    assert [s["tab_id"] for s in client.get("/api/browser/sends").json()] == [TAB]


def test_a_form_whose_tab_closed_before_final_validation_has_no_tab_to_be_sent_in(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "reviewed")
    assert [_lock(client, app_id), _lock(client, app_id, then="/failure")] == [204, 204]

    assert _authorize(client, app_id, "reviewed") == 204

    assert [s["tab_id"] for s in client.get("/api/browser/sends").json()] == [None]


def test_a_lifted_lock_says_when_its_application_ended_sent_or_dropped_and_its_hosts(
    engine: Engine, client: TestClient
):
    sent, dropped = _app(engine, "reviewed"), _app(engine, "reviewed")
    page = {"Origin": "http://127.0.0.1"}
    for app_id in (sent, dropped):
        assert [_lock(client, app_id), _lock(client, app_id, then="/set")] == [204, 204]
        validate = f"/api/applications/{app_id}/validate-and-authorize"
        assert client.post(validate, json={"state": "reviewed"}, headers=page).status_code == 204
    lifted = {"status": "lifted", "tab_id": TAB}  # the tab stays open for the send

    assert client.get(f"/api/browser/locks/{sent}").json() == lifted
    assert client.post(f"/api/browser/sends/{sent}", json={}).status_code == 204
    drop = client.post(
        f"/api/applications/{dropped}/drop", json={"reasons": ["salary"]}, headers=page
    )
    assert drop.status_code == 204

    ended = {"status": "lifted", "tab_id": None, "ended": True, "hosts": ["jobs.example.org"]}
    assert [client.get(f"/api/browser/locks/{a}").json() for a in (sent, dropped)] == [ended] * 2


def test_a_lock_that_cannot_be_set_is_recorded_on_the_application_and_a_retry_locks_again(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "answers_checked")
    assert _lock(client, app_id) == 204

    assert _lock(client, app_id, then="/failure") == 204

    assert _stored(engine, app_id) == ("answers_checked", "fill_lock_failed")
    assert client.get("/api/browser/locks").json() == []
    assert client.get(f"/api/browser/locks/{app_id}").json() == {"status": "failed", "tab_id": None}
    assert _lock(client, app_id, then="/failure") == 409  # reported twice: recorded once
    assert _lock(client, app_id, then="/set") == 409  # the ended lock is never set

    assert _lock(client, app_id, NEXT_TAB) == 204  # the next run's tab
    assert _stored(engine, app_id) == ("answers_checked", None)
    assert client.get("/api/browser/locks").json() == [
        {"application_id": app_id, "tab_id": NEXT_TAB, "set": False, **HOSTS}
    ]


def test_a_report_about_another_tab_than_the_locked_one_changes_nothing(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "answers_checked")
    assert _lock(client, app_id) == 204
    assert _lock(client, app_id, NEXT_TAB) == 204  # replaced: TAB's reports are stale

    assert _lock(client, app_id, TAB, then="/set") == 409
    assert _lock(client, app_id, TAB, then="/failure") == 409

    assert _stored(engine, app_id) == ("answers_checked", None)
    assert client.get(f"/api/browser/locks/{app_id}").json() == {
        "status": "pending",
        "tab_id": NEXT_TAB,
    }


def test_the_lock_routes_validate_their_request_and_refuse_a_web_page(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "answers_checked")
    foreign = _app(engine, "answers_checked")
    with Session(engine) as session, session.begin():
        session.get_one(Application, foreign).user_id = 2

    assert client.post(f"/api/browser/locks/{app_id}", json={"tab_id": True}).status_code == 422
    assert client.post(f"/api/browser/locks/{app_id}", json={"tab_id": -1}).status_code == 422
    assert client.post(f"/api/browser/locks/{app_id}", json={}).status_code == 422
    assert _lock(client, foreign) == 404
    assert _lock(client, 999) == 404
    page = {"Origin": "https://jobs.example.org"}
    refused = client.post(f"/api/browser/locks/{app_id}", json={"tab_id": TAB}, headers=page)
    assert refused.status_code == 403
    assert client.get("/api/browser/locks").json() == []
