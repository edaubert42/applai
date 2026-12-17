"""A LinkedIn Easy Apply form gets this application's CV (#1011): the form_filler uploads the
plan's CV on every fill there, reports the date of the CV card selected, and Review blocks a
card of another day. The real app, SQLite and hook; the models are mocked."""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine
from test_form_filler import (  # type: ignore[import-not-found]
    CV_NAME,
    FILLED,
    _checked,  # pyright: ignore[reportPrivateUsage]
    _client,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _plan,  # pyright: ignore[reportPrivateUsage]
    opens_its_tab,
)
from test_form_reader import (  # type: ignore[import-not-found]
    EXTENSION,
    LINKEDIN,
    Chrome,
    _get,  # pyright: ignore[reportPrivateUsage]
)
from test_form_reader import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentError, AgentResult, AgentSpec, FailureKind, Usage
from applai.watch.scan import local_now

USAGE = Usage(model="claude-sonnet-5-5", duration_ms=1, cost_usd=0.01)
NO_PROBLEM = AgentResult(output={"problems": []}, usage=USAGE)
OTHER_DAY = {"severity": "blocking", "field": "CV", "message": "cv_not_this_application"}

pytestmark = pytest.mark.usefixtures("profile_with_cv")


def _day(days_ago: int) -> str:
    """A date the CV card shows, days_ago before the candidate's day."""
    return (local_now().date() - timedelta(days=days_ago)).isoformat()


def _filled(cv_date: str | None) -> AgentResult:
    """The form_filler's run: the form filled, the CV card selected showing cv_date."""
    output = {"fields": FILLED, "error": None, "unread_fields": [], "cv_date": cv_date}
    return AgentResult(output=output, usage=USAGE)


def _linkedin(engine: Engine) -> int:
    """An Easy Apply application whose answers are checked: its form opens from the offer."""
    return _checked(engine, LINKEDIN, form_url=None)


def _fillers(backend: Chrome) -> list[AgentSpec]:
    return [spec for spec in backend.specs if spec.name == "form_filler"]


def _attached(spec: AgentSpec) -> list[str]:
    """The served names of the files a form_filler run is told to upload."""
    actions = json.loads(spec.input)["actions"]
    return [Path(a["value"]).name for a in actions if a["kind"] == "attach"]


@pytest.mark.parametrize(("days_ago", "problems", "gate"), [(2, [OTHER_DAY], 409), (0, [], 204)])
def test_a_linkedin_cv_card_of_another_day_is_blocking_and_gets_no_send_authorization(
    tmp_path: Path, engine: Engine, days_ago: int, problems: list[dict[str, str]], gate: int
):
    application_id = _linkedin(engine)
    backend = Chrome(_filled(_day(days_ago)), NO_PROBLEM, during=opens_its_tab(engine))
    path = f"/api/applications/{application_id}"

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        review = client.get(f"{path}/review").json()
        note = {"state": "reviewed", "note": "C'est bien mon CV."}  # it lets none through
        authorized = client.post(f"{path}/validate-and-authorize", json=note)

    assert (review["state"], review["problems"]) == ("reviewed", problems)
    assert authorized.status_code == gate
    if problems:
        assert authorized.json()["detail"] == "validation_fill_again"
    application = _get(engine, application_id)
    assert (application.send_authorized_at is None) == bool(problems)


def test_a_linkedin_fill_again_uploads_the_plans_cv_once_more_and_clears_the_other_day(
    tmp_path: Path, engine: Engine
):
    application_id = _linkedin(engine)
    backend = Chrome(_filled(_day(2)), NO_PROBLEM, _filled(_day(0)), NO_PROBLEM,
                     during=opens_its_tab(engine))  # fmt: skip
    path = f"/api/applications/{application_id}"

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        blocked = client.get(f"{path}/review").json()["problems"]
        again = client.post(f"{path}/fill-again").status_code
        _fills(client)
        review = client.get(f"{path}/review").json()

    first, second = _fillers(backend)
    assert (blocked, again) == ([OTHER_DAY], 204)
    assert _attached(first) == _attached(second) == [CV_NAME]
    assert "filled_before" not in json.loads(second.input)  # LinkedIn: the plan's CV each fill
    assert (review["state"], review["problems"]) == ("reviewed", [])


FAILURES: dict[str, tuple[AgentResult | Exception, str]] = {
    "upload refused": (AgentError("form_filler", FailureKind.UNKNOWN), "fill_agent_failed"),
    "no such date": (_filled("2026-02-30"), "fill_agent_unreadable"),
}


@pytest.mark.parametrize("failure", FAILURES)
def test_a_failed_linkedin_fill_moves_nothing_and_a_retry_uploads_the_cv_once(
    tmp_path: Path, engine: Engine, failure: str
):
    result, code = FAILURES[failure]
    application_id = _linkedin(engine)
    backend = Chrome(result, _filled(_day(0)), NO_PROBLEM, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        failed = _get(engine, application_id)
        retried = _plan(client, application_id)
        _fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    assert (failed.state, failed.fill_error) == ("answers_checked", code)
    assert failed.filled_fields is None
    first, second = _fillers(backend)
    assert _attached(first) == _attached(second) == [CV_NAME]  # once each run
    assert "filled_before" not in json.loads(second.input)
    assert (retried, review["state"], review["problems"], review["fill_error"]) == (
        202, "reviewed", [], None)  # fmt: skip
    assert sends == []  # nothing sent
