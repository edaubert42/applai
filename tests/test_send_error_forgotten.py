"""A form filled again, or its answers reopened, forgets the error of the send before; in the
real app, the models mocked."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from chrome_filling import (
    ADDRESS,
    ask_for_fills,
    fill_client,
    filled_result,
    validate_and_authorize,
)
from chrome_reading import EXTENSION, Chrome, chrome_app, get_application
from chrome_reading import engine as engine  # fixture
from chrome_refilling import Relocking, fill_again, filled_in_chrome
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, FailureKind, Usage
from applai.app import create_app
from applai.control import supervisor
from applai.models import Application
from applai.watch.scan import local_now

pytestmark = pytest.mark.usefixtures("profile_with_cv")

USAGE = Usage(model="claude-sonnet-5-5", duration_ms=30000, cost_usd=0.2)
REVIEWED = AgentResult(output={"problems": []}, usage=USAGE)


def _send_fails(client: TestClient, application_id: int, reason: str = "captcha") -> int:
    """The extension reports it could not send."""
    url = f"/api/browser/sends/{application_id}/failure"
    return client.post(url, json={"reason": reason}, headers=EXTENSION).status_code


def _review(client: TestClient, application_id: int) -> dict[str, Any]:
    return client.get(f"/api/applications/{application_id}/review").json()


def _row(client: TestClient, application_id: int) -> dict[str, Any]:
    groups = client.get("/api/applications").json()
    return next(row for rows in groups.values() for row in rows if row["id"] == application_id)


def _stale_error(engine: Engine, application_id: int, **more: Any) -> None:
    """A send error kept beside a later ask, as written before applAI forgot it."""
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, application_id)
        application.send_error, application.send_authorized_at = "send_captcha", None
        application.fast_apply_at = None  # a failed send or a later ask: the candidate's to send
        for column, value in more.items():
            setattr(application, column, value)


def test_fill_again_forgets_the_send_error_and_its_alarm_and_keeps_the_trace(
    tmp_path: Path, engine: Engine
):
    application_id = filled_in_chrome(engine, tmp_path, "validated")
    app = chrome_app(tmp_path, Chrome(), None)  # without applAI's address: no run

    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert _send_fails(client, application_id) == 204  # no tick before the fill again
        marked = _row(client, application_id)["blocked"]
        assert fill_again(client, application_id) == 204
        late = _send_fails(client, application_id)  # the same report again
        supervisor.tick(engine, tmp_path, app.state.watch.runner, local_now)
        review, row = _review(client, application_id), _row(client, application_id)
        trace = client.get(f"/api/applications/{application_id}/trace").json()

    assert marked == {"stage": "send", "error": "send_captcha", "step": "send_by_hand"}
    assert late == 409
    assert (review["send_error"], row["send_error"], row["blocked"]) == (None, None, None)
    acts = [(act["action"], act["error"]) for act in trace["supervisions"]]
    assert acts == [("blocked", "send_captcha")]


def test_reopening_the_answers_forgets_the_send_error(tmp_path: Path, engine: Engine):
    application_id = filled_in_chrome(engine, tmp_path, "reviewed")
    _stale_error(engine, application_id)
    app = create_app(tmp_path, frontend_dir=tmp_path / "none")

    with TestClient(app, base_url="http://127.0.0.1") as client:
        reopened = client.post(f"/api/applications/{application_id}/reopen-answers").status_code
        review = _review(client, application_id)

    assert (reopened, review["state"], review["send_error"]) == (204, "drafted", None)


def test_resuming_from_the_extension_after_a_sign_in_forgets_the_send_error(
    tmp_path: Path, engine: Engine
):
    application_id = filled_in_chrome(engine, tmp_path, "validated")
    asked_at = datetime.now(UTC).replace(tzinfo=None)
    paused = "fill_again_sign_in_needed"
    _stale_error(engine, application_id, fill_error=paused, fill_again_at=asked_at)

    with fill_client(tmp_path, Chrome(), None) as client:
        url = f"/api/browser/signed-in/{application_id}"
        asked = client.post(url, headers=EXTENSION).status_code
        review = _review(client, application_id)

    assert (asked, review["fill_again"]) == (204, True)
    assert (review["send_error"], review["send_authorized"]) == (None, False)


def test_a_fill_kept_forgets_the_send_error(tmp_path: Path, engine: Engine):
    application_id = filled_in_chrome(engine, tmp_path, "validated")
    _stale_error(engine, application_id, fill_again_at=datetime.now(UTC).replace(tzinfo=None))
    relocking = Relocking(application_id)
    backend = Chrome(filled_result(), REVIEWED, during=relocking)

    with fill_client(tmp_path, backend, ADDRESS) as client:
        relocking.client = client
        ask_for_fills(client)
        review = _review(client, application_id)

    assert (review["state"], review["fill_again"]) == ("reviewed", False)
    assert review["send_error"] is None


def test_a_send_failing_after_the_new_fill_shows_its_own_error(tmp_path: Path, engine: Engine):
    application_id = filled_in_chrome(engine, tmp_path, "validated")
    relocking = Relocking(application_id)
    backend = Chrome(filled_result(), REVIEWED, during=relocking)

    with fill_client(tmp_path, backend) as client:
        relocking.client = client
        _send_fails(client, application_id)
        fill_again(client, application_id)
        ask_for_fills(client)
        filled = _review(client, application_id)
        authorized = validate_and_authorize(client, application_id).status_code
        failed = _send_fails(client, application_id, "no_button")
        review = _review(client, application_id)
        trace = client.get(f"/api/applications/{application_id}/trace").json()

    assert (filled["state"], filled["send_error"]) == ("reviewed", None)
    assert (authorized, failed) == (204, 204)
    assert (review["state"], review["send_error"]) == ("validated", "send_no_button")
    errors = [act["error"] for act in trace["supervisions"]]
    assert errors == ["send_captcha", "send_no_button"]


def test_a_fill_again_that_fails_shows_its_own_error_and_nothing_reads_as_sent(
    tmp_path: Path, engine: Engine
):
    application_id = filled_in_chrome(engine, tmp_path, "validated")
    relocking = Relocking(application_id)
    timeout = AgentError("form_filler", FailureKind.TIMEOUT)
    backend = Chrome(timeout, filled_result(), REVIEWED, during=relocking)

    with fill_client(tmp_path, backend) as client:
        relocking.client = client
        _send_fails(client, application_id)
        fill_again(client, application_id)
        ask_for_fills(client)
        review = _review(client, application_id)
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()
        authorized = client.post(f"/api/applications/{application_id}/authorize-send")
        retried = fill_again(client, application_id)
        ask_for_fills(client)
        again = _review(client, application_id)

    assert (review["state"], review["fill_error"]) == ("validated", "fill_agent_timeout")
    assert (review["send_error"], review["send_authorized"]) == (None, False)
    assert (sends, authorized.status_code, retried) == ([], 409, 204)
    assert (again["state"], again["fill_error"], again["send_error"]) == ("reviewed", None, None)
    assert get_application(engine, application_id).state == "reviewed"
