"""On a site that keeps the CVs it was sent, a form gets this application's CV (LinkedIn's Easy
Apply, #1011; one listing them to choose from, as Welcome to the Jungle): the form_filler uploads
the plan's CV on every fill there, picks none of the kept ones, reports the date of the CV card
selected, and Review blocks a card of another day. The real app, SQLite and hook; the models are
mocked."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from chrome_filling import (
    CV_NAME,
    FILLED,
    ask_for_fills,
    checked_application,
    fill_client,
    opens_its_tab,
    plan_fill,
)
from chrome_reading import (
    CV,
    EXTENSION,
    LINKEDIN,
    NAME,
    Chrome,
    add_application,
    get_application,
)
from chrome_reading import engine as engine  # fixture
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentSpec, FailureKind, Usage
from applai.models import Application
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


# The CVs the site keeps, each under the name this application's has too.
KEPT: dict[str, Any] = {
    "label": "Sélectionnez votre CV",
    "type": "radio",
    "required": False,
    "options": [f"{CV_NAME} 88 KB, ajouté le 16/12/2026", "Ajouter un nouveau CV"],
}


def _linkedin(engine: Engine) -> int:
    """An Easy Apply application whose answers are checked: its form opens from the offer."""
    return checked_application(engine, LINKEDIN, form_url=None)


def _listed(engine: Engine) -> int:
    """An application whose answers are checked, its form listing the CVs the site keeps."""
    read_at = datetime.now(UTC).replace(tzinfo=None)
    form = [NAME, CV, KEPT]
    return add_application(
        engine, state="answers_checked", form_fields=form, read_in_chrome_at=read_at
    )


SITES = {"linkedin": _linkedin, "kept CVs listed": _listed}


def _fillers(backend: Chrome) -> list[AgentSpec]:
    return [spec for spec in backend.specs if spec.name == "form_filler"]


def _attached(spec: AgentSpec) -> list[str]:
    """The served names of the files a form_filler run is told to upload."""
    actions = json.loads(spec.input)["actions"]
    return [Path(a["value"]).name for a in actions if a["kind"] == "attach"]


SHOWN: dict[str, tuple[int | str | None, list[dict[str, str]], int]] = {
    "two days ago": (2, [OTHER_DAY], 409),
    "today": (0, [], 204),
    "no date": (None, [], 204),  # a card just uploaded may show none
    "no such day": ("2026-02-30", [OTHER_DAY], 409),
}


@pytest.mark.parametrize("site", SITES)
@pytest.mark.parametrize("shown", SHOWN)
def test_a_kept_cv_card_of_another_day_is_blocking_and_gets_no_send_authorization(
    tmp_path: Path, engine: Engine, shown: str, site: str
):
    day, problems, gate = SHOWN[shown]
    cv_date = _day(day) if isinstance(day, int) else day  # days before the candidate's day
    application_id = SITES[site](engine)
    backend = Chrome(_filled(cv_date), NO_PROBLEM, during=opens_its_tab(engine))
    path = f"/api/applications/{application_id}"

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"{path}/review").json()
        note = {"state": "reviewed", "note": "C'est bien mon CV."}  # it lets none through
        authorized = client.post(f"{path}/validate-and-authorize", json=note)

    assert (review["state"], review["problems"]) == ("reviewed", problems)
    assert authorized.status_code == gate
    if problems:
        assert authorized.json()["detail"] == "validation_fill_again"
    application = get_application(engine, application_id)
    assert (application.send_authorized_at is None) == bool(problems)


@pytest.mark.parametrize("site", SITES)
def test_a_fill_again_uploads_the_plans_cv_once_more_picks_no_kept_one_and_clears_the_other_day(
    tmp_path: Path, engine: Engine, site: str
):
    application_id = SITES[site](engine)
    fills = (_filled(_day(2)), NO_PROBLEM, _filled(_day(0)), NO_PROBLEM)
    backend = Chrome(*fills, during=opens_its_tab(engine))
    path = f"/api/applications/{application_id}"

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        blocked = client.get(f"{path}/review").json()["problems"]
        again = client.post(f"{path}/fill-again").status_code
        ask_for_fills(client)
        review = client.get(f"{path}/review").json()

    first, second = _fillers(backend)
    assert (blocked, again) == ([OTHER_DAY], 204)
    assert _attached(first) == _attached(second) == [CV_NAME]
    assert "filled_before" not in json.loads(second.input)  # the plan's CV each fill
    for spec in (first, second):
        sent = json.loads(spec.input)
        assert "choices" not in sent
        assert {a["field"] for a in sent["actions"]} == {0, 1}  # the kept CVs' list: no action
        assert "a form\n   that scrolls sideways at its left edge" in spec.system_prompt
    assert (review["state"], review["problems"]) == ("reviewed", [])


def test_a_fill_again_drops_the_kept_cv_an_earlier_plan_and_fill_picked(
    tmp_path: Path, engine: Engine
):
    application_id = _listed(engine)
    fills = (_filled(None), NO_PROBLEM, _filled(None), NO_PROBLEM)
    backend = Chrome(*fills, during=opens_its_tab(engine))
    path = f"/api/applications/{application_id}"
    picked = {"field": 2, "label": KEPT["label"]}
    kept = KEPT["options"][:1]

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        with Session(engine) as session, session.begin():  # as stored before a kept CV was no pick
            application = session.get_one(Application, application_id)
            choose = {**picked, "kind": "choose", "value": kept}
            application.fill_plan = [*(application.fill_plan or []), choose]
            choice = {**picked, "options": kept, "rests_on": "base_answers", "text": "{}"}
            application.fill_choices = [choice]
        assert client.post(f"{path}/fill-again").status_code == 204
        ask_for_fills(client)
        review = client.get(f"{path}/review").json()

    sent = json.loads(_fillers(backend)[1].input)
    assert {a["field"] for a in sent["actions"]} == {0, 1}
    assert (review["state"], review["choices"]) == ("reviewed", [])


def test_kept_cvs_first_met_on_a_page_not_read_block_another_day_and_protect_the_next_fill(
    tmp_path: Path, engine: Engine
):
    application_id = checked_application(engine)
    first = AgentResult(
        output={**_filled(_day(2)).output, "unread_fields": [{**KEPT, "page": 2}]}, usage=USAGE
    )
    fills = (first, NO_PROBLEM, _filled(_day(0)), NO_PROBLEM)
    backend = Chrome(*fills, during=opens_its_tab(engine))
    path = f"/api/applications/{application_id}"

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        blocked = client.get(f"{path}/review").json()["problems"]
        assert client.post(f"{path}/fill-again").status_code == 204
        ask_for_fills(client)
        review = client.get(f"{path}/review").json()

    first_run, second = _fillers(backend)
    assert "cv_date" in first_run.json_schema["properties"]  # asked before the list is known
    assert OTHER_DAY in blocked and OTHER_DAY not in review["problems"]
    assert "filled_before" not in json.loads(second.input)
    assert _attached(second) == [CV_NAME]


def test_a_day_shown_by_a_site_that_keeps_no_cv_blocks_nothing(tmp_path: Path, engine: Engine):
    application_id = checked_application(engine)
    backend = Chrome(_filled(_day(2)), NO_PROBLEM, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()

    assert (review["state"], OTHER_DAY in review["problems"]) == ("reviewed", False)


def test_a_linkedin_upload_refused_moves_nothing_and_a_retry_uploads_the_cv_once(
    tmp_path: Path, engine: Engine
):
    refused = AgentError("form_filler", FailureKind.UNKNOWN)  # the run ends on the refused upload
    application_id = _linkedin(engine)
    backend = Chrome(refused, _filled(_day(0)), NO_PROBLEM, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        failed = get_application(engine, application_id)
        retried = plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    assert (failed.state, failed.fill_error) == ("answers_checked", "fill_agent_failed")
    assert failed.filled_fields is None
    first, second = _fillers(backend)
    assert _attached(first) == _attached(second) == [CV_NAME]  # once each run
    assert "filled_before" not in json.loads(second.input)
    assert (retried, review["state"], review["problems"]) == (202, "reviewed", [])
    assert review["fill_error"] is None
    assert sends == []  # nothing sent
