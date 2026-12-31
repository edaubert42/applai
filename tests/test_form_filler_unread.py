"""A form of several pages the form_reader could not read to its end: the form_filler reports
the fields it met beyond the last page read, and the candidate sees them before sending, in the
real app; the models are mocked, the hook is real."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from chrome_filling import (
    CV_NAME,
    FILLED,
    LOCALES,
    TAB,
    ask_for_fills,
    checked_application,
    fill_client,
    open_its_tab,
    opens_its_tab,
    path_refused,
    plan_fill,
)
from chrome_reading import EXTENSION, FORM, NAME, Chrome, add_application, get_application
from chrome_reading import engine as engine  # fixture
from chrome_refilling import OLD_PNG, REFUSED, Relocking, fill_again, filled_in_chrome
from fake_microsoft import FakeMicrosoft
from sqlalchemy import Engine

from applai.agents import AgentResult, Usage
from applai.chrome.settings import STATE
from applai.trace import trace

pytestmark = pytest.mark.usefixtures("profile_with_cv")

USAGE = Usage(model="claude-sonnet-5-5", duration_ms=95000, cost_usd=0.61)
REVIEWED = AgentResult(output={"problems": []}, usage=USAGE)  # the model finds no problem
type Unread = dict[str, Any]
YEARS: Unread = {"label": "Années d'expérience", "type": "select", "required": True,
                 "options": ["0-2", "3-5", "6+"], "page": 3}  # fmt: skip
VISA: Unread = {"label": "Avez-vous besoin d'un visa ?", "type": "radio", "required": True,
                "options": ["Oui", "Non"], "page": 3}  # fmt: skip
REFERRAL: Unread = {"label": "Parrainage", "type": "text", "required": False, "options": [],
                    "page": 2}  # fmt: skip
# An « Experience » entry SmartRecruiters opened from the CV on the page read, left in error.
ENTRY: Unread = {
    "label": "Title",
    "type": "text",
    "required": True,
    "options": [],
    "page": 1,
    "error": "This field is required",
}
SITE_ENTRY = {"severity": "blocking", "field": "Title", "message": "site_entry_error"}


def _with_unread(*unread: dict[str, Any]) -> AgentResult:
    """The form_filler fills the read page and lists what it met beyond it."""
    output = {"fields": FILLED, "error": None, "unread_fields": list(unread)}
    return AgentResult(output=output, usage=USAGE)


def _fast_applying(engine: Engine) -> int:
    """Jeanne Dupont's application, its answers checked, fast apply on."""
    return checked_application(engine, fast_apply_at=datetime.now(UTC).replace(tzinfo=None))


def test_unread_fields_are_stored_and_the_review_blocks_each_required_one_and_warns_of_others(
    tmp_path: Path, engine: Engine
):
    application_id = checked_application(engine)
    visa = {**VISA, "page": 4}
    unread = [REFERRAL, YEARS, visa]  # page 3 joins the form, the first with a required field
    backend = Chrome(_with_unread(*unread), REVIEWED, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()

    application = get_application(engine, application_id)
    assert (application.state, application.unread_fields) == ("drafted", [REFERRAL, visa])
    assert review["problems"] == [
        {"severity": "blocking", "field": "Années d'expérience", "message": "required_empty"},
        {"severity": "warning", "field": "Parrainage", "message": "unread_field:2"},
        {"severity": "blocking", "field": "Avez-vous besoin d'un visa ?",
         "message": "unread_field:4"}]  # fmt: skip
    worded = json.loads((LOCALES / "fr.json").read_text())["message.unread_field"]
    shown = "page 3 : champ non lu, à remplir dans l\N{RIGHT SINGLE QUOTATION MARK}onglet"
    assert worded.replace("{detail}", "3") == shown
    assert "message.unread_field" in json.loads((LOCALES / "en.json").read_text())


def test_the_filler_lists_later_pages_fills_none_but_the_cv_and_never_sends(
    tmp_path: Path, engine: Engine
):
    at = datetime.now(UTC).replace(tzinfo=None)  # its plan attaches no file: one page read
    application_id = add_application(engine, state="answers_checked", form_fields=[NAME],
                                  read_in_chrome_at=at)  # fmt: skip
    allowed: list[bool] = []

    def during(settings: Path) -> None:  # the CV upload of a later page
        open_its_tab(settings)
        copy = json.loads((settings.parent / STATE).read_text())["uploads"][0]
        allowed.append(not path_refused(settings, copy))

    backend = Chrome(_with_unread(), during=during)
    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)

    [spec] = backend.specs
    [hook] = backend.hooks
    sent, schema = json.loads(spec.input), spec.json_schema
    assert sent["actions"] == [
        {"field": 0, "label": "Nom complet", "kind": "fill", "value": "Jeanne Dupont"}
    ]
    assert sent["cv"] == hook["state"]["uploads"][0] and Path(sent["cv"]).name == CV_NAME
    assert hook["readable"] == [f"uploads/{CV_NAME}"]
    assert allowed == [True]
    assert "unread_fields" in schema["required"]
    item = schema["properties"]["unread_fields"]["items"]
    assert set(item["required"]) == {"label", "type", "required", "options", "page"}
    prompt = " ".join(spec.system_prompt.split())
    assert "list each field you meet in unread_fields and fill none of them" in prompt
    assert "except a file field asking for the CV" in prompt
    assert "When a page cannot be turned without filling it, stop there" in prompt
    assert "Never click a send button" in prompt


def test_fast_apply_never_sends_an_application_with_a_required_unread_field(
    tmp_path: Path, engine: Engine
):
    application_id = _fast_applying(engine)
    blank = _with_unread()  # the page joined the form: no fact settles its choice
    blank.output["choices"] = {"2": {"options": None, "rests_on": None}}
    backend = Chrome(_with_unread(YEARS), REVIEWED, blank, REVIEWED, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend, microsoft=FakeMicrosoft()) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        ask_for_fills(client)
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    application = get_application(engine, application_id)
    assert (application.state, application.send_authorized_at) == ("reviewed", None)
    assert application.fast_apply_stopped == "required_empty"
    assert sends == []


def test_a_fill_with_no_unread_field_behaves_as_today(tmp_path: Path, engine: Engine):
    application_id = _fast_applying(engine)
    backend = Chrome(_with_unread(), REVIEWED, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend, microsoft=FakeMicrosoft()) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    application = get_application(engine, application_id)
    assert (application.filled_fields, application.unread_fields) == (FILLED, [])
    assert (application.state, application.fast_apply_stopped) == ("validated", None)
    assert review["problems"] == []
    to_send = {"application_id": application_id, "url": FORM, "tab_id": TAB}
    assert sends == [to_send | {"labels": ["Nom complet", "CV"]}]


def test_an_entry_the_site_left_in_error_blocks_the_review_and_the_form_gate_even_with_a_note(
    tmp_path: Path, engine: Engine
):
    application_id = checked_application(engine)
    unread = [ENTRY, REFERRAL]  # on the page read, then on a page past it
    backend = Chrome(_with_unread(*unread), REVIEWED, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        note = {"note": "Supprimée dans l'onglet."}
        checked = client.post(f"/api/applications/{application_id}/form-checked", json=note)

    application = get_application(engine, application_id)
    assert (application.state, application.unread_fields) == ("reviewed", unread)
    assert review["problems"] == [
        SITE_ENTRY,
        {"severity": "warning", "field": "Parrainage", "message": "unread_field:2"},
    ]
    assert checked.status_code == 409  # never form_checked: no send authorization
    assert application.send_authorized_at is None
    worded = json.loads((LOCALES / "fr.json").read_text())["message.site_entry_error"]
    assert worded == "Une entrée ouverte par le site est en erreur."
    assert "message.site_entry_error" in json.loads((LOCALES / "en.json").read_text())


def test_fast_apply_never_sends_an_application_with_an_entry_the_site_left_in_error(
    tmp_path: Path, engine: Engine
):
    application_id = _fast_applying(engine)
    optional = _with_unread({**ENTRY, "required": False})
    backend = Chrome(optional, REVIEWED, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend, microsoft=FakeMicrosoft()) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    application = get_application(engine, application_id)
    assert (application.state, application.send_authorized_at) == ("reviewed", None)
    assert application.fast_apply_stopped == "review_problem"
    assert application.review_problems == [{**SITE_ENTRY}]
    assert sends == []


UNREADABLE = {
    "on a page read": _with_unread({**YEARS, "page": 1}),  # the form of one page read: page 1
    "out of order": _with_unread(YEARS, REFERRAL),  # page 3, then page 2
    "an empty error": _with_unread({**ENTRY, "error": ""}),
    "not a field": AgentResult(output={"fields": FILLED, "error": None,
                                       "unread_fields": [{"label": "Visa"}]}, usage=USAGE),
}  # fmt: skip


@pytest.mark.parametrize("result", UNREADABLE)
def test_unread_fields_that_cannot_be_read_fail_the_fill_move_nothing_and_fill_again_reruns(
    tmp_path: Path, engine: Engine, result: str
):
    application_id = filled_in_chrome(engine, tmp_path, "reviewed")
    relocking = Relocking(application_id)
    backend = Chrome(UNREADABLE[result], _with_unread(REFERRAL), REVIEWED, during=relocking)

    with fill_client(tmp_path, backend) as client:
        relocking.client = client
        fill_again(client, application_id)
        ask_for_fills(client)
        failed = get_application(engine, application_id)
        shown = client.get(f"/api/applications/{application_id}/screenshot").content
        review = client.get(f"/api/applications/{application_id}/review").json()
        ran = len(backend.hooks)
        retried = fill_again(client, application_id)
        ask_for_fills(client)

    assert (failed.state, failed.filled_fields, failed.unread_fields, shown) == (
        "reviewed", REFUSED, None, OLD_PNG)  # fmt: skip
    assert (failed.fill_error, review["fill_error"]) == ("fill_agent_unreadable",) * 2
    assert (ran, retried) == (1, 204)
    application = get_application(engine, application_id)
    assert (application.state, application.unread_fields) == ("reviewed", [REFERRAL])
    runs = trace(engine, application.offer_id).runs
    mismatch = result in ("not a field", "an empty error")
    expected = "schema_mismatch" if mismatch else "unreadable_output"
    assert [(run.agent, run.outcome) for run in runs[:2]] == [
        ("form_filler", expected), ("form_filler", "ok")]  # fmt: skip
