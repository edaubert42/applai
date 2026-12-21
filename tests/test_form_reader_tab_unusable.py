# pyright: reportPrivateUsage=false
"""A copilot form_reader run whose tab Chrome never lists in its group says so (#1171): its own
outcome, not « Chrome not connected », with the hook's last refusal as its reason."""

import json
import subprocess
import time
from pathlib import Path

import httpx2
import pytest
import test_chrome_hook as ch  # type: ignore[import-not-found]
import test_copilot_tab as ct  # type: ignore[import-not-found]
from chrome_reading import (
    CV,
    NAME,
    Chrome,
    chrome_app,
    chrome_call,
    chrome_hook,
    form_read,
    get_application,
    served_app,
    wait_until,
)
from chrome_reading import engine as engine  # fixture
from sqlalchemy import Engine
from test_chrome_hook import applai as applai  # type: ignore[import-not-found]

from applai.texts import form_reader
from applai.trace import trace

pytestmark = pytest.mark.usefixtures("profile_with_cv")

READER = form_reader.AGENT

# What the agent wrote when its tab was refused, as on 2026-12-21.
NOT_LISTED = "Mon onglet n'apparaît pas dans le groupe d'onglets Chrome"


def _never_listed(settings: Path) -> None:
    """Chrome answers, but lists its group without the candidate's tab: a call on it is refused."""
    chrome_hook(settings, "PreToolUse", "tabs_context_mcp")
    blank = {"availableTabs": [{"tabId": ch.BLANK_TAB, "url": "about:blank"}]}
    chrome_hook(settings, "PostToolUse", "tabs_context_mcp", blank)
    assert chrome_call(settings, "PreToolUse", "find", tabId=ct.TAB, query="Nom") == 2


def test_a_copilot_read_whose_tab_is_never_listed_says_so_and_a_retry_reads_once_in_that_tab(
    tmp_path: Path, engine: Engine
) -> None:
    def during(settings: Path) -> None:
        if len(backend.hooks) == 1:
            _never_listed(settings)
        else:
            ct._hook_flow(settings, url, ct.TAB, ch.BLANK_TAB)

    failed_read = form_read(error="chrome_not_connected", reason=NOT_LISTED)
    backend = Chrome(failed_read, form_read(NAME, CV), during=during)
    app = chrome_app(tmp_path, backend, clock=lambda: ct.NOON)
    with served_app(app) as url:
        aid = ct._post(url, "/api/browser/copilot", ct._body(), True).json()["application_id"]
        got = lambda: get_application(engine, aid)  # noqa: E731
        wait_until(lambda: got().form_agent_error is not None and ct._idle(app, READER, aid))
        failed = got()
        rows = httpx2.get(f"{url}/api/applications").json()["in_progress"]
        row = next(r for r in rows if r["id"] == aid)
        services = {r["id"]: r for r in httpx2.get(f"{url}/api/services").json()["agents"]}
        resumed = ct._post(url, f"/api/applications/{aid}/resume-capture")
        retried = ct._post(url, f"/api/applications/{aid}/retry-capture")
        wait_until(lambda: got().form_fields is not None and ct._idle(app, READER, aid))
        read = got()

    # its own outcome and error, on the row with « Réessayer », the state not moved
    assert (failed.state, failed.form_fields) == ("created", None)
    assert failed.form_agent_error == row["form_agent_error"] == "form_agent_tab"
    assert row["cause"] == {"code": "tab_unusable", "count": None}
    runs = [r for r in trace(engine, read.offer_id).runs if r.agent == READER]
    assert [r.outcome for r in runs] == ["tab_unusable", "ok"]
    # Services keeps Chrome green, and does not take it for Claude's own failure
    chrome, reader = services["claude_in_chrome"], services[READER]
    assert (chrome["state"], chrome["hint"]) == ("green", None)
    assert reader["state"] != "red"
    # the hook's last refusal is the reason kept, not the agent's own guess
    reason = failed.form_agent_reason
    assert reason is not None and f"Your tab {ct.TAB} is not in the group yet" in reason
    # only « Réessayer » runs it again: once, in the candidate's tab, the error cleared
    assert (resumed.status_code, retried.status_code) == (409, 202)
    tabs = [json.loads(s.input)["tab_id"] for s in backend.specs if s.name == READER]
    assert tabs == [ct.TAB, ct.TAB]
    assert [h["state"]["tab"] for h in backend.hooks[:2]] == [ct.TAB, ct.TAB]
    assert read.state != "created"
    assert (read.form_agent_error, read.form_agent_reason) == (None, None)


def test_a_refusal_after_a_wait_is_kept_with_what_another_call_wrote_meanwhile(
    tmp_path: Path, applai: ch.Applai
) -> None:
    agent = ch.Agent(tmp_path / "run", applai)
    agent.open_tab(locked=False)
    agent.edit_state(lock_within_s=2)
    tool = f"{ch.CHROME}computer"
    click = {
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": {"action": "left_click", "coordinate": [1, 1], "tabId": ch.AGENT_TAB},
    }
    command = agent.hook("PreToolUse", tool)
    assert command is not None
    waiting = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    assert waiting.stdin is not None
    waiting.stdin.write(json.dumps(click))
    waiting.stdin.close()
    time.sleep(0.5)  # the click waits for the lock, outside the state's lock
    shot = {"tool_input": ch.SCREENSHOT, "tool_response": ch.screenshot(ch.PNG, "image/png")}
    assert agent.run("PostToolUse", tool, shot).returncode == 0
    assert waiting.wait(timeout=30) == 2  # refused once its wait ends
    assert waiting.stderr is not None and "not locked" in waiting.stderr.read()

    state = json.loads(agent.state_path.read_text())
    assert state["screenshots"] == 1  # the other call's record, not replaced
    assert state["refused"].startswith(f"Your tab {ch.AGENT_TAB} is not locked")
