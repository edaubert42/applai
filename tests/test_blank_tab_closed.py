# pyright: reportPrivateUsage=false
"""The form_reader and the form_filler close their tab group's blank tab as their last browser
call, so a run leaves no tab group behind in Chrome (#776); their own tab stays open."""

import base64
import json
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any

import chrome_filling as cf
import chrome_hook_agent as ch
import chrome_reading as listed
import copilot_tab_hook as ct
import httpx2
import pytest
from chrome_hook_agent import applai as applai  # fixture
from chrome_reading import (
    EXTENSION,
    FORM,
    NAME,
    Chrome,
    add_application,
    agent_opens_its_tab,
    chrome_app,
    form_read,
    get_application,
    served_app,
    wait_until,
)
from chrome_reading import engine as engine  # fixture
from sqlalchemy import Engine

from applai.chrome.settings import STATE
from applai.form import form_filler
from applai.form.review.screen import SCREENSHOT
from applai.texts import form_reader

pytestmark = pytest.mark.usefixtures("profile_with_cv")

BLANK, MINE = 101, 102  # the tabs agent_opens_its_tab lists: the group's blank tab, the agent's
assert (listed.BLANK["tabId"], listed.MINE["tabId"]) == (BLANK, MINE)


def test_both_prompts_close_the_groups_blank_tab_last_and_never_their_own():
    filler = " ".join(form_filler.SYSTEM_PROMPT.split())
    reader = " ".join(form_reader.SYSTEM_PROMPT.split())

    assert "After the screenshot, as your last browser call," in filler
    assert "After reading the last page, as your last browser call," in reader
    for prompt in (filler, reader):
        assert ("close your group's blank tab with tabs_close_mcp: the blank tab your first "
                "tabs_context_mcp listed, never your own tab.") in prompt  # fmt: skip
        assert "Never close it earlier" in prompt  # Claude in Chrome would lose the agent's tab
        assert "When that call is refused or fails, return your result as it is." in prompt
        assert "After an error, close nothing." in prompt  # a sign-in stop resumes in the group
        assert "You never close your tab" in prompt


def _run_ends(agent: ch.Agent, tab: int) -> None:
    """The agent fills its tab, locked, then takes its screenshot."""
    shot = [{"type": "image", "data": base64.b64encode(cf.PNG).decode(), "mimeType": "image/png"}]
    for name, tool_input in (("navigate", {"url": ch.FORM, "tabId": tab}),
                             ("computer", {**ct.CLICK, "tabId": tab}),
                             ("find", {"query": "Envoyer", "tabId": tab})):  # fmt: skip
        assert ch.allowed(agent.call(name, tool_input)), name
    assert ch.allowed(agent.call("computer", {"action": "screenshot", "tabId": tab}, response=shot))
    assert any(agent.state_path.parent.glob("screenshot-*"))


def test_the_hook_lets_the_blank_tab_close_at_the_end_of_a_run_and_never_the_agents_tab(
    tmp_path: Path, applai: ch.Applai
):
    plain = ch.Agent(tmp_path / "plain", applai)
    plain.open_tab()
    _run_ends(plain, ch.AGENT_TAB)

    assert not ch.allowed(plain.call("tabs_close_mcp", {"tabId": ch.AGENT_TAB}))
    assert ch.allowed(plain.call("tabs_close_mcp", {"tabId": ch.BLANK_TAB}))
    assert applai.locks() == [
        {"application_id": applai.application_id, "tab_id": ch.AGENT_TAB, "set": True,
         **ch.OFFER_HOSTS}]  # fmt: skip

    copilot_id = add_application(applai.engine, state="answers_checked")
    copilot = ct.working_agent(tmp_path / "copilot", applai, copilot_id)
    blank = [(ch.BLANK_TAB, "")]
    assert ch.allowed(copilot.call("tabs_context_mcp", {"createIfEmpty": True}, blank))
    applai.locks()  # the extension takes the group
    assert ch.allowed(copilot.call("tabs_context_mcp", {}, [*blank, (ct.TAB, ch.FORM)]))
    assert json.loads(copilot.state_path.read_text())["tab_listed"] is True
    set_at = f"{applai.url}/api/browser/locks/{copilot_id}/set"
    assert httpx2.post(set_at, json={"tab_id": ct.TAB}).status_code == 204
    _run_ends(copilot, ct.TAB)

    refused = copilot.call("tabs_close_mcp", {"tabId": ct.TAB})
    assert not ch.allowed(refused) and f"tab {ct.TAB}" in refused.stderr
    assert ch.allowed(copilot.call("tabs_close_mcp", {"tabId": ch.BLANK_TAB}))
    state = json.loads(copilot.state_path.read_text())
    assert (state["tab"], state["tab_listed"]) == (ct.TAB, True)  # the close changes no record


def _claude_code(settings: Path, event: str, tool: str, tool_input: dict[str, Any]) -> int | None:
    """Claude Code running the hook the settings give for event on one Claude in Chrome call:
    its exit code, or None when no hook matches that call."""
    tool = f"mcp__claude-in-chrome__{tool}"
    for group in json.loads(settings.read_text())["hooks"].get(event, []):
        if re.fullmatch(group["matcher"], tool):
            call = {"hook_event_name": event, "tool_name": tool, "tool_input": tool_input}
            command = shlex.split(group["hooks"][0]["command"])
            done = subprocess.run(command, input=json.dumps(call), text=True, capture_output=True)
            return done.returncode
    return None


def _closes_last(settings: Path, closing: str) -> None:
    """The agent's last browser call: tabs_close_mcp refused (on its own tab), or let through
    on the blank tab, then failing in Claude in Chrome."""
    if closing == "refused":
        assert _claude_code(settings, "PreToolUse", "tabs_close_mcp", {"tabId": MINE}) == 2
        return
    assert _claude_code(settings, "PreToolUse", "tabs_close_mcp", {"tabId": BLANK}) == 0
    assert _claude_code(settings, "PostToolUseFailure", "tabs_close_mcp", {"tabId": BLANK}) is None


@pytest.mark.parametrize("closing", ["refused", "failed"])
def test_a_reader_run_whose_close_is_refused_or_fails_keeps_its_fields(
    tmp_path: Path, engine: Engine, closing: str
):
    application_id = add_application(engine)
    locks: list[tuple[str, int | None]] = []

    def lock() -> None:
        now = httpx2.get(f"{url}/api/browser/locks/{application_id}").json()
        locks.append((now["status"], now["tab_id"]))

    def during(settings: Path) -> None:
        agent_opens_its_tab(settings, url, application_id)
        lock()
        _closes_last(settings, closing)

    app = chrome_app(tmp_path, Chrome(form_read(NAME), during=during))
    with served_app(app) as url:
        httpx2.put(f"{url}/api/applications/{application_id}/form-url", json={"url": FORM})
        wait_until(lambda: get_application(engine, application_id).state != "created")
        lock()

    application = get_application(engine, application_id)
    assert application.form_fields == [NAME] and application.form_agent_error is None
    assert application.state in ("form_captured", "drafted")  # drafting runs on after it
    assert locks == [("set", MINE), ("pending", None)]  # the read stored ends its tab's lock


@pytest.mark.parametrize("closing", ["refused", "failed"])
def test_a_filler_run_whose_close_is_refused_or_fails_keeps_its_fields_and_screenshot(
    tmp_path: Path, engine: Engine, closing: str
):
    application_id = cf.checked_application(engine)

    def during(settings: Path) -> None:
        agent_opens_its_tab(settings, url, application_id)
        cf.take_screenshots(settings, tab=MINE)
        _closes_last(settings, closing)
        assert json.loads((settings.parent / STATE).read_text())["tab"] == MINE

    app = chrome_app(tmp_path, Chrome(cf.filled_result(), during=during))
    with served_app(app) as url:
        assert httpx2.post(f"{url}/api/applications/{application_id}/fill").status_code == 202
        wait_until(lambda: get_application(engine, application_id).fill_plan is not None)
        httpx2.get(f"{url}/api/browser/locks", headers=EXTENSION)  # starts the form_filler
        wait_until(lambda: get_application(engine, application_id).filled_fields is not None)
        lock = httpx2.get(f"{url}/api/browser/locks/{application_id}").json()

    application = get_application(engine, application_id)
    assert (application.filled_fields, application.fill_error) == (cf.FILLED, None)
    assert application.state in ("filled", "reviewed")  # Review runs on after it
    stored = tmp_path / "applications" / str(application_id) / SCREENSHOT
    assert stored.read_bytes() == cf.LAST
    assert (lock["status"], lock["tab_id"]) == ("set", MINE)
