"""The send lock on a filling agent's tab (ADR 0011): ApplAI tracks each agent's tab and whether
the extension locked it, records lock failures, and lifts the lock at final validation."""

import base64
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.app import create_app
from applai.database import open_database
from applai.models import Application, Offer

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
FORM = "https://jobs.example.org/brindille-logistique/chef-de-quai/apply"
EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
TAB, NEXT_TAB = 102, 205


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    write_profile_without_cv_sources(tmp_path)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    eng = open_database(tmp_path)
    yield eng
    eng.dispose()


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

    assert pending == [{"application_id": app_id, "tab_id": TAB, "set": False}]
    assert client.get("/api/browser/locks").json() == [
        {"application_id": app_id, "tab_id": TAB, "set": True}
    ]
    assert client.get(f"/api/browser/locks/{app_id}").json() == {"status": "set", "tab_id": TAB}


def test_final_validation_lifts_the_lock_and_the_send_authorization_is_served_to_send(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "reviewed")
    assert _lock(client, app_id) == 204
    assert _lock(client, app_id, then="/set") == 204

    done = client.post(  # from ApplAI's own page
        f"/api/applications/{app_id}/validate-and-authorize",
        json={"state": "reviewed"},
        headers={"Origin": "http://127.0.0.1"},
    )

    assert done.status_code == 204
    assert client.get("/api/browser/locks").json() == []
    assert client.get(f"/api/browser/locks/{app_id}").json()["status"] == "lifted"
    assert client.get("/api/browser/sends").json() == [{"application_id": app_id, "url": FORM}]
    assert _lock(client, app_id) == 409  # a lifted application's agent takes no lock again


def test_fill_again_after_final_validation_does_not_revive_the_lifted_lock(
    engine: Engine, client: TestClient
):
    fields = [{"label": "Prénom", "type": "text", "required": True}]
    plan = [{"field": 0, "label": "Prénom", "kind": "fill", "value": "Jeanne"}]
    app_id = _app(engine, "reviewed", form_fields=fields, fill_plan=plan)
    assert _lock(client, app_id) == 204
    assert _lock(client, app_id, then="/set") == 204
    local = {"Origin": "http://127.0.0.1"}
    validate = client.post(
        f"/api/applications/{app_id}/validate-and-authorize",
        json={"state": "reviewed"},
        headers=local,
    )
    assert validate.status_code == 204
    assert client.post(f"/api/applications/{app_id}/fill-again", headers=local).status_code == 204
    shot = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 16).decode()
    refill = client.post(
        f"/api/browser/fills/{app_id}",
        json={"fields": [{"field": 0, "value": "Jeanne"}], "screenshot": shot},
    )
    assert refill.status_code == 204

    assert client.get("/api/browser/locks").json() == []
    assert client.get(f"/api/browser/locks/{app_id}").json() == {
        "status": "pending",
        "tab_id": None,
    }
    assert _lock(client, app_id, TAB, then="/failure") == 409
    assert _stored(engine, app_id) == ("reviewed", None)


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
        {"application_id": app_id, "tab_id": NEXT_TAB, "set": False}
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
