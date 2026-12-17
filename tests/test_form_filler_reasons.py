"""A file field the form_filler could not fill says why (#1020): the reason the tool or the hook
gave the agent is kept with the field and shown in the trace, the application stays out of
final validation, and a fill again attaches each file once. The real app, SQLite and hook; the
models are mocked."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_form_filler import (  # type: ignore[import-not-found]
    CV_NAME,
    _client,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _plan,  # pyright: ignore[reportPrivateUsage]
    opens_its_tab,
)
from test_form_reader import (  # type: ignore[import-not-found]
    EXTENSION,
    NAME,
    Chrome,
    _application,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
)
from test_form_reader import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentResult, Usage
from applai.models import DraftAnswer
from applai.texts.capture import MAX_LABEL
from applai.trace import trace

RESUME: dict[str, Any] = {"label": "Resume/CV", "type": "file", "required": False, "options": []}
LETTER: dict[str, Any] = {"label": "Cover Letter", "type": "file", "required": False,
                          "options": []}  # fmt: skip
LETTER_NAME = "Lettre_de_motivation_Jeanne_Dupont.pdf"
LETTER_TEXT = "Madame, Monsieur,\n\nLe suivi des données de Brightlake m'intéresse.\n\nCordialement,"
HOOK_SAID = "Attach only CV_Jeanne_Dupont.pdf, with the paths you were given: refused."
TOOL_SAID = "No file input found: « Attach » opens the system file picker."
USAGE = Usage(model="claude-sonnet-5-5", duration_ms=1, cost_usd=0.01)
NO_PROBLEM = AgentResult(output={"problems": []}, usage=USAGE)


pytestmark = pytest.mark.usefixtures("profile_with_cv")


def _checked(engine: Engine) -> int:
    """Jeanne Dupont's application read in Chrome, a Greenhouse form embedded in Brightlake's
    site with a CV and a letter field, its letter accepted at the gate."""
    read_at = datetime.now(UTC).replace(tzinfo=None)
    application_id = _application(engine, state="answers_checked",
                                  form_fields=[NAME, RESUME, LETTER],
                                  read_in_chrome_at=read_at)  # fmt: skip
    with Session(engine) as session, session.begin():
        session.add(DraftAnswer(user_id=1, application_id=application_id, agent_run_id=None,
                                kind="cover_letter", field_index=2, label=LETTER["label"],
                                sentences=[], text=LETTER_TEXT, status="accepted"))  # fmt: skip
    return application_id


def _filled(cv: str = HOOK_SAID, letter: str = TOOL_SAID) -> AgentResult:
    """The form_filler's run: the name typed, the CV refused by the hook, the letter's input not
    found, each with the reason the agent was given."""
    fields = [{"field": 0, "value": "Jeanne Dupont", "file": None, "unfilled": None},
              {"field": 1, "value": None, "file": None, "unfilled": "refused", "reason": cv},
              {"field": 2, "value": None, "file": None, "unfilled": "not_found",
               "reason": letter}]  # fmt: skip
    return AgentResult(output={"fields": fields, "error": None, "unread_fields": []}, usage=USAGE)


def _all_filled() -> AgentResult:
    fields = [{"field": 0, "value": "Jeanne Dupont", "file": None, "unfilled": None},
              {"field": 1, "value": None, "file": [CV_NAME], "unfilled": None},
              {"field": 2, "value": None, "file": [LETTER_NAME], "unfilled": None}]  # fmt: skip
    return AgentResult(output={"fields": fields, "error": None, "unread_fields": []}, usage=USAGE)


def _attached(spec_input: str) -> list[tuple[int, str]]:
    """The files a form_filler run is told to attach, by their field and served name."""
    actions = json.loads(spec_input)["actions"]
    return [(a["field"], Path(a["value"]).name) for a in actions if a["kind"] == "attach"]


def _unfilled(client: TestClient, application_id: int) -> list[dict[str, Any]]:
    return client.get(f"/api/applications/{application_id}/trace").json()["unfilled_fields"]


WHY = [{"field": 1, "label": "Resume/CV", "unfilled": "refused", "reason": HOOK_SAID},
       {"field": 2, "label": "Cover Letter", "unfilled": "not_found", "reason": TOOL_SAID}]  # fmt: skip


def test_a_file_field_refused_or_not_found_keeps_its_reason_and_the_trace_shows_it(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    backend = Chrome(_filled(), NO_PROBLEM, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        shown = _unfilled(client, application_id)

    [filler, _] = backend.specs
    told = " ".join(filler.system_prompt.split())
    assert "reason, the words the tool or the hook gave you" in told
    assert _attached(filler.input) == [(1, CV_NAME), (2, LETTER_NAME)]
    application = _get(engine, application_id)
    assert application.state == "reviewed"
    assert [f.get("reason") for f in application.filled_fields or []] == [
        None, HOOK_SAID, TOOL_SAID]  # fmt: skip
    assert shown == WHY


def test_an_application_missing_its_cv_and_letter_stays_out_of_final_validation(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    backend = Chrome(_filled(), NO_PROBLEM, during=opens_its_tab(engine))
    path = f"/api/applications/{application_id}"

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        review = client.get(f"{path}/review").json()
        checked = client.post(f"{path}/form-checked", json={}).status_code
        validated = client.post(f"{path}/validate-and-authorize",
                                json={"state": "reviewed"}).status_code  # fmt: skip
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    assert review["problems"] == [
        {"severity": "blocking", "field": "Resume/CV", "message": "cv_missing"},
        {"severity": "blocking", "field": "Cover Letter", "message": "letter_missing"}]  # fmt: skip
    assert (checked, validated) == (409, 409)
    application = _get(engine, application_id)
    assert (application.state, application.send_authorized_at, sends) == ("reviewed", None, [])


def test_a_fill_again_after_files_refused_attaches_each_file_once_and_clears_the_reasons(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    backend = Chrome(_filled(), NO_PROBLEM, _all_filled(), NO_PROBLEM,
                     during=opens_its_tab(engine))  # fmt: skip
    path = f"/api/applications/{application_id}"

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        again = client.post(f"{path}/fill-again").status_code
        _fills(client)
        _fills(client)  # the next minute's ask: filled again, nothing runs
        shown = _unfilled(client, application_id)
        review = client.get(f"{path}/review").json()

    first, second = [spec for spec in backend.specs if spec.name == "form_filler"]
    assert again == 204
    assert _attached(first.input) == _attached(second.input) == [(1, CV_NAME), (2, LETTER_NAME)]
    assert "a file the field already holds is attached: never upload it again" in " ".join(
        second.system_prompt.split())  # fmt: skip
    assert len(backend.hooks) == 2  # one run per ask, never a third
    assert (shown, review["problems"]) == ([], [])


def test_a_reason_too_long_fails_the_run_moves_nothing_and_a_retry_fills_once(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    backend = Chrome(_filled(cv="x" * (MAX_LABEL + 1)), _filled(), NO_PROBLEM,
                     during=opens_its_tab(engine))  # fmt: skip

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        failed = _get(engine, application_id)
        review = client.get(f"/api/applications/{application_id}/review").json()
        retried = _plan(client, application_id)  # « Réessayer »
        _fills(client)
        _fills(client)
        shown = _unfilled(client, application_id)

    assert (failed.state, failed.filled_fields) == ("answers_checked", None)
    assert (failed.fill_error, review["fill_error"]) == ("fill_agent_unreadable",) * 2
    assert retried == 202
    assert len(backend.hooks) == 2  # the failed run and the retry, nothing more
    application = _get(engine, application_id)
    assert (application.state, shown) == ("reviewed", WHY)
    runs = trace(engine, application.offer_id).runs
    assert [(run.agent, run.outcome) for run in runs[:2]] == [
        ("form_filler", "schema_mismatch"), ("form_filler", "ok")]  # fmt: skip
