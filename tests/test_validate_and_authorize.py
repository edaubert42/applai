"""« Tout est bon, envoyer »: the form check, final validation and send authorization of one
application in one click and one transaction (ADR 0003)."""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.app import create_app
from applai.database import open_database
from applai.form.review_form import REQUIRED_EMPTY
from applai.models import Application, Label, Offer, StateChange

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
FORM = "https://jobs.example.org/example-foods/1/apply"
BLOCKING = {"field": "Pourquoi Example Foods ?", "severity": "blocking", "message": "Hors sujet."}
EMPTY = {"field": "Téléphone", "severity": "blocking", "message": REQUIRED_EMPTY}


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    write_profile_without_cv_sources(tmp_path)
    eng = open_database(tmp_path)
    yield eng
    eng.dispose()


@pytest.fixture
def client(tmp_path: Path, engine: Engine) -> Iterator[TestClient]:
    app = create_app(tmp_path, frontend_dir=tmp_path / "none", clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client


def _app(engine: Engine, state: str, user_id: int = 1, **columns: Any) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=user_id, url=f"https://jobs.example.org/example-foods/{uuid4()}",
            title="Data analyst", company="Example Foods", state="accepted",
        )  # fmt: skip
        session.add(offer)
        session.flush()
        columns.setdefault("review_problems", [])
        app = Application(user_id=user_id, offer_id=offer.id, state=state, form_url=FORM, **columns)
        session.add(app)
        session.flush()
        return app.id


def _post(client: TestClient, app_id: int, body: dict[str, Any]):
    return client.post(f"/api/applications/{app_id}/validate-and-authorize", json=body)


def _stored(engine: Engine, app_id: int) -> tuple[str, Any, list[Any], list[Any]]:
    """State, send authorization, state changes and labels (level, decision, reasons,
    correction) of an application."""
    with Session(engine) as session:
        app = session.get_one(Application, app_id)
        changes = session.scalars(
            select(StateChange).where(StateChange.application_id == app_id).order_by(StateChange.id)
        )
        labels = session.scalars(
            select(Label).where(Label.application_id == app_id).order_by(Label.id)
        )
        moves = [(c.from_state, c.to_state) for c in changes]
        decisions = [(lb.level, lb.decision, lb.reasons, lb.correction) for lb in labels]
        return app.state, app.send_authorized_at, moves, decisions


def test_one_click_checks_the_form_validates_and_authorizes_a_reviewed_application(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "reviewed")

    body = {"state": "reviewed", "corrected_fields": ["Téléphone"]}
    assert _post(client, app_id, body).status_code == 204

    state, authorized, moves, labels = _stored(engine, app_id)
    assert (state, authorized) == ("validated", NOON.replace(tzinfo=None))
    assert moves == [("reviewed", "form_checked"), ("form_checked", "validated")]
    assert labels == [
        ("form", "edited", ["Téléphone"], True), ("application", "validated", [], False),
    ]  # fmt: skip
    review = client.get(f"/api/applications/{app_id}/review").json()
    assert (review["state"], review["send_authorized"]) == ("validated", True)


def test_one_click_records_only_the_steps_still_missing(engine: Engine, client: TestClient):
    checked = _app(engine, "form_checked")
    validated = _app(engine, "validated", send_error="send_captcha")

    assert _post(client, checked, {"state": "form_checked"}).status_code == 204
    assert _post(client, validated, {"state": "validated"}).status_code == 204

    state, authorized, moves, labels = _stored(engine, checked)
    assert (state, authorized, moves) == (
        "validated", NOON.replace(tzinfo=None), [("form_checked", "validated")],
    )  # fmt: skip
    assert labels == [("application", "validated", [], False)]
    state, authorized, moves, labels = _stored(engine, validated)
    assert (state, authorized, moves, labels) == ("validated", NOON.replace(tzinfo=None), [], [])
    review = client.get(f"/api/applications/{validated}/review").json()
    assert (review["send_authorized"], review["send_error"]) == (True, None)


@pytest.mark.parametrize(
    ("state", "columns", "sent", "code"),
    [
        ("reviewed", {"fill_again_at": NOON}, "reviewed", "validation_filling_again"),
        ("validated", {"fill_again_at": NOON}, "validated", "validation_filling_again"),
        ("form_checked", {}, "reviewed", "validation_stale"),
        ("reviewed", {"review_problems": [BLOCKING]}, "reviewed", "validation_blocking"),
        ("reviewed", {"review_problems": [EMPTY]}, "reviewed", "validation_required_empty"),
        ("reviewed", {"review_problems": None}, "reviewed", "validation_review_pending"),
        ("validated", {"send_authorized_at": NOON}, "validated", "validation_authorized"),
    ],
)
def test_a_refused_step_moves_nothing_and_authorizes_nothing(
    engine: Engine, client: TestClient, state: str, columns: dict[str, Any], sent: str, code: str
):
    app_id = _app(engine, state, **columns)
    before = _stored(engine, app_id)

    refused = _post(client, app_id, {"state": sent})

    assert (refused.status_code, refused.json()["detail"]) == (409, code)
    assert _stored(engine, app_id) == before
    assert (before[1] is None) == ("send_authorized_at" not in columns)


def test_a_retry_after_success_is_refused_as_stale_and_authorizes_once(
    engine: Engine, client: TestClient
):
    app_id = _app(engine, "reviewed")
    assert _post(client, app_id, {"state": "reviewed"}).status_code == 204
    after = _stored(engine, app_id)

    again = _post(client, app_id, {"state": "reviewed"})

    assert (again.status_code, again.json()["detail"]) == (409, "validation_stale")
    assert _stored(engine, app_id) == after


def test_one_click_validates_its_request_and_owner(engine: Engine, client: TestClient):
    validated, foreign = _app(engine, "validated"), _app(engine, "reviewed", user_id=2)
    sent = _app(engine, "sent")

    assert _post(client, foreign, {"state": "reviewed"}).status_code == 404
    assert _post(client, 99999, {"state": "reviewed"}).status_code == 404
    assert _post(client, sent, {"state": "sent"}).status_code == 422
    assert _post(client, validated, {}).status_code == 422
    fields = {"state": "validated", "corrected_fields": ["Téléphone"]}
    assert _post(client, validated, fields).status_code == 422
    refused = _post(client, validated, {"state": "validated"} | {"other": 1})
    assert refused.status_code == 422
    assert _stored(engine, validated) == ("validated", None, [], [])
    evil = client.post(
        f"/api/applications/{validated}/validate-and-authorize",
        json={"state": "validated"}, headers={"Origin": "https://evil.example"},
    )  # fmt: skip
    assert evil.status_code == 403
    assert _stored(engine, validated) == ("validated", None, [], [])
