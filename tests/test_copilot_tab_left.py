# pyright: reportPrivateUsage=false
"""Copilot: the candidate's tab leaving the form's site stops the agent working in it (#610)."""

import json
import shlex
import subprocess
from pathlib import Path
from typing import Any

import chrome_filling as cf
import chrome_hook_agent as ch
import copilot_tab_hook as ct
import httpx2
import pytest
from chrome_reading import (
    CV,
    EXTENSION,
    FORM_HOSTS,
    NAME,
    Chrome,
    add_application,
    chrome_app,
    form_read,
    get_application,
    served_app,
    wait_until,
)
from chrome_reading import engine as engine  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from applai.chrome.settings import STATE
from applai.form.fill_queue import FORM_FILLER
from applai.texts import form_reader

pytestmark = pytest.mark.usefixtures("profile_with_cv")

TAB, TAB2, NOON = ct.TAB, ct.TAB2, ct.NOON
LOCKS = "/api/browser/locks"


def _left(url: str, aid: int, tab: int = TAB) -> int:
    """The extension's report that the tab left the lock's hosts."""
    body = {"tab_id": tab, "reason": "left_site"}
    return httpx2.post(f"{url}{LOCKS}/{aid}/failure", json=body, headers=EXTENSION).status_code


def _lock_of(url: str, aid: int) -> dict[str, Any] | None:
    listed = httpx2.get(f"{url}{LOCKS}", headers=EXTENSION).json()
    return next((lock for lock in listed if lock["application_id"] == aid), None)


def _stopped(settings: Path) -> bool:
    """Whether the hook stops the agent on its next call in its tab."""
    hooks = json.loads(settings.read_text())["hooks"]["PreToolUse"][0]["hooks"]
    call = {"hook_event_name": "PreToolUse", "tool_name": "mcp__claude-in-chrome__find",
            "tool_input": {"query": "Nom", "tabId": TAB}}  # fmt: skip
    done = subprocess.run(shlex.split(hooks[0]["command"]), input=json.dumps(call), text=True,
                          capture_output=True)  # fmt: skip
    return done.returncode == 0 and json.loads(done.stdout or "{}").get("continue") is False


def _row(url: str, aid: int) -> dict[str, Any]:
    rows = httpx2.get(f"{url}/api/applications").json()["in_progress"]
    return next(r for r in rows if r["id"] == aid)


def _leaves_in_run(seen: dict[str, Any], url: str, settings: Path) -> None:
    aid = int(json.loads((settings.parent / STATE).read_text())["application_id"])
    seen["lock"] = _lock_of(url, aid)
    seen["left"], seen["again"] = _left(url, aid), _left(url, aid)
    seen["stopped"] = _stopped(settings)


def test_copilot_tab_leaving_the_site_during_the_fill_stops_it_and_retry_fills_the_same_tab(
    tmp_path: Path, engine: Engine
) -> None:
    seen: dict[str, Any] = {}

    def during(settings: Path) -> None:
        run = len(backend.hooks)
        ct.run_hook_flow(settings, url, TAB, ch.BLANK_TAB if run == 1 else 111, shot=run == 3)
        if run == 2:
            _leaves_in_run(seen, url, settings)

    backend = Chrome(form_read(NAME, CV), cf.filled_result(), cf.filled_result(), during=during)
    app = chrome_app(tmp_path, backend, clock=lambda: NOON)
    with served_app(app) as url:
        aid = ct.post_to_app(url, "/api/browser/copilot", ct.tab_body(), True).json()[
            "application_id"
        ]
        got = lambda: get_application(engine, aid)  # noqa: E731
        wait_until(lambda: got().state == "answers_checked" and got().fill_plan is not None)
        httpx2.get(f"{url}{LOCKS}", headers=EXTENSION)
        wait_until(lambda: got().fill_error is not None and ct.agent_idle(app, FORM_FILLER, aid))
        stopped, row, lock_after = got(), _row(url, aid), _lock_of(url, aid)
        retry = ct.post_to_app(url, f"/api/applications/{aid}/fill")
        wait_until(lambda: _lock_of(url, aid) is None and got().state == "filled")

    hosts = backend.hooks[1]["state"]["hosts"]
    assert seen["lock"]["tab_id"] == TAB and seen["lock"]["hosts"] == hosts == ["jobs.lever.co"]
    assert seen["lock"]["working"] is True
    assert (seen["left"], seen["again"], seen["stopped"]) == (204, 409, True)
    assert (stopped.state, stopped.fill_error, stopped.filled_fields) == (
        "answers_checked", "fill_tab_left", None)  # fmt: skip
    assert (stopped.copilot_tab_id, stopped.lock_tab, lock_after) == (TAB, None, None)
    assert row["cause"] == {"code": "tab_left", "count": None}
    in_tab = ct.runs_in_tab(backend)
    assert retry.status_code == 202 and len(in_tab) == 3  # nothing filled twice
    inputs = [json.loads(spec.input) for spec in in_tab[1:]]
    assert [i["tab_id"] for i in inputs] == [TAB, TAB]
    texts = [[a for a in i["actions"] if a["kind"] == "fill"] for i in inputs]
    assert texts[0] and texts[0] == texts[1]  # the drafted answers, again
    assert (got().state, got().fill_error, got().copilot_tab_id) == ("filled", None, TAB)


def test_copilot_tab_leaving_the_site_during_capture_stops_it_and_retry_reads_the_same_tab(
    tmp_path: Path, engine: Engine
) -> None:
    seen: dict[str, Any] = {}

    def during(settings: Path) -> None:
        run = len(backend.hooks)
        ct.run_hook_flow(settings, url, TAB, ch.BLANK_TAB if run == 1 else 111)
        if run == 1:
            _leaves_in_run(seen, url, settings)

    backend = Chrome(form_read(NAME, CV), form_read(NAME, CV), during=during)
    app = chrome_app(tmp_path, backend, clock=lambda: NOON)
    with served_app(app) as url:
        aid = ct.post_to_app(url, "/api/browser/copilot", ct.tab_body(), True).json()[
            "application_id"
        ]
        got = lambda: get_application(engine, aid)  # noqa: E731
        wait_until(
            lambda: got().fill_error is not None and ct.agent_idle(app, form_reader.AGENT, aid)
        )
        stopped, row = got(), _row(url, aid)
        retry = ct.post_to_app(url, f"/api/applications/{aid}/retry-capture")
        wait_until(lambda: got().form_fields is not None)

    assert seen["lock"]["hosts"] == ["jobs.lever.co"]
    assert (seen["left"], seen["again"], seen["stopped"]) == (204, 409, True)
    assert (stopped.state, stopped.form_fields, stopped.copilot_tab_id) == ("created", None, TAB)
    assert (stopped.fill_error, stopped.form_agent_error) == ("fill_tab_left", "form_agent_failed")
    assert row["cause"] == {"code": "tab_left", "count": None}
    assert retry.status_code == 202 and len(backend.specs) == 2
    assert [json.loads(spec.input)["tab_id"] for spec in backend.specs] == [TAB, TAB]
    assert (got().fill_error, got().form_agent_error) == (None, None)


def test_resuming_an_application_whose_tab_left_during_capture_reads_it_again(
    tmp_path: Path, engine: Engine
) -> None:
    seen: dict[str, Any] = {}

    def post_tab(url: str, aid: int) -> int:
        tab = f"{url}/api/browser/code-fills/{aid}/tab"
        return httpx2.post(tab, json={"tab_id": TAB}, headers=EXTENSION).status_code

    def during(settings: Path) -> None:
        run = len(backend.hooks)
        ct.run_hook_flow(settings, url, TAB, ch.BLANK_TAB if run == 1 else 111)
        if run == 1:
            _leaves_in_run(seen, url, settings)
            aid = int(json.loads((settings.parent / STATE).read_text())["application_id"])
            seen["resumed"] = ct.post_to_app(url, f"/api/applications/{aid}/resume").status_code
            seen["early"] = post_tab(url, aid), get_application(engine, aid).fill_error

    backend = Chrome(form_read(NAME, CV), form_read(NAME, CV), during=during)
    app = chrome_app(tmp_path, backend, clock=lambda: NOON)
    with served_app(app) as url:
        aid = ct.post_to_app(url, "/api/browser/copilot", ct.tab_body(), True).json()[
            "application_id"
        ]
        got = lambda: get_application(engine, aid)  # noqa: E731
        wait_until(
            lambda: got().fill_error is not None and ct.agent_idle(app, form_reader.AGENT, aid)
        )
        posted = post_tab(url, aid)
        wait_until(lambda: got().form_fields is not None)

    assert (seen["resumed"], seen["early"]) == (202, (409, "fill_tab_left"))  # still running
    assert posted == 202
    assert [json.loads(spec.input)["tab_id"] for spec in backend.specs] == [TAB, TAB]
    assert (got().fill_error, got().form_agent_error, got().resume_asked_at) == (None, None, None)


def test_a_left_site_report_counts_only_while_an_agent_works_in_a_copilot_tab(
    tmp_path: Path, engine: Engine
) -> None:
    noon = NOON.replace(tzinfo=None)
    copilot = add_application(engine, state="answers_checked", lock_set_at=noon, lock_tab=TAB,
                              copilot_at=noon, copilot_tab_id=TAB)  # fmt: skip
    plain = add_application(engine, state="answers_checked", lock_set_at=noon, lock_tab=TAB2)
    with TestClient(chrome_app(tmp_path, Chrome()), base_url="http://127.0.0.1") as client:
        listed = client.get(LOCKS, headers=EXTENSION).json()

        def left(aid: int, tab: int, reason: str = "left_site") -> int:
            body = {"tab_id": tab, "reason": reason}
            url = f"{LOCKS}/{aid}/failure"
            return client.post(url, json=body, headers=EXTENSION).status_code

        codes = [left(copilot, TAB), left(plain, TAB2), left(copilot, TAB2),
                 left(copilot, TAB, "elsewhere")]  # fmt: skip

    assert [sorted(lock) for lock in listed] == [
        ["allowed_hosts", "application_id", "copilot", "set", "tab_id"],
        ["allowed_hosts", "application_id", "set", "tab_id"],
    ]
    assert codes == [409, 409, 409, 422]
    for aid, tab in ((copilot, TAB), (plain, TAB2)):
        kept = get_application(engine, aid)
        assert (kept.lock_tab, kept.fill_error, kept.form_agent_error) == (tab, None, None)
    assert get_application(engine, copilot).copilot_tab_id == TAB


def test_a_copilot_lock_says_working_while_an_agent_works_in_its_tab_even_without_hosts(
    tmp_path: Path, engine: Engine
) -> None:
    noon = NOON.replace(tzinfo=None)
    copilot = add_application(engine, lock_set_at=noon, lock_tab=TAB, copilot_at=noon,
                              copilot_tab_id=TAB, form_url="not a web page")  # fmt: skip
    plain = add_application(engine, state="filled", lock_set_at=noon, lock_tab=TAB2)
    app = chrome_app(tmp_path, Chrome())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        runner = app.state.watch.runner
        with runner._observed(form_reader.AGENT, copilot), runner._observed(FORM_FILLER, plain):
            during = client.get(LOCKS, headers=EXTENSION).json()
        after = client.get(LOCKS, headers=EXTENSION).json()

    assert during == [{"application_id": copilot, "tab_id": TAB, "set": True, "working": True,
                       "copilot": True},
                      {"application_id": plain, "tab_id": TAB2, "set": True,
                       **FORM_HOSTS}]  # fmt: skip
    assert [sorted(lock) for lock in after] == [  # no host for a form that is no web page
        ["application_id", "copilot", "set", "tab_id"],
        ["allowed_hosts", "application_id", "set", "tab_id"],
    ]
