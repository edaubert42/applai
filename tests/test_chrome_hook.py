"""The hook that holds a filling agent to its one tab and its form's site (ADR 0011): the
settings file ApplAI passes to `claude -p --chrome` is written, then its hook command runs on
recorded Claude in Chrome tool calls, allowed and refused, no browser needed."""

import json
import re
import shlex
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from applai.chrome import hook_settings

FORM = "https://jobs.lever.co/brindille-logistique/4f2a-chef-de-quai/apply"
OFFER = "https://brindille-logistique.example.org/offres/chef-de-quai"
LINKEDIN = "https://www.linkedin.com/jobs/view/4012345678/"
JOBTEASER = "https://www.jobteaser.com/fr/job-offers/5c1e-chef-de-quai"
EMPLOYER_FORM = "https://carrieres.brindille-logistique.example.org/postuler/chef-de-quai"
CHROME = "mcp__claude-in-chrome__"
BLANK_TAB, AGENT_TAB, OTHER_TAB = 101, 102, 103
Tabs = Sequence[tuple[int, str]]


class Agent:
    """One filling agent's session: runs each recorded call through the settings' hooks."""

    def __init__(self, directory: Path, form_url: str | None = FORM, offer_url: str = OFFER):
        self.settings_path = hook_settings(directory, form_url, offer_url)
        self.settings: dict[str, Any] = json.loads(self.settings_path.read_text())

    def hook(self, event: str, tool: str) -> list[str] | None:
        for group in self.settings["hooks"].get(event, []):
            if re.fullmatch(group["matcher"], tool):
                return shlex.split(group["hooks"][0]["command"])
        return None

    def run(
        self, event: str, tool: str, payload: dict[str, Any]
    ) -> subprocess.CompletedProcess[str]:
        command = self.hook(event, tool)
        assert command is not None, f"no {event} hook for {tool}"
        return subprocess.run(
            command,
            input=json.dumps({"hook_event_name": event, "tool_name": tool, **payload}),
            capture_output=True,
            text=True,
            timeout=30,
        )

    def call(
        self, name: str, tool_input: dict[str, Any] | None = None, tabs: Tabs = ()
    ) -> subprocess.CompletedProcess[str]:
        """Run a tool call's PreToolUse hook, then, when allowed, its PostToolUse hook."""
        tool = CHROME + name
        before = self.run("PreToolUse", tool, {"tool_input": tool_input or {}})
        if before.returncode == 0 and self.hook("PostToolUse", tool) is not None:
            after = self.run(
                "PostToolUse",
                tool,
                {"tool_input": tool_input or {}, "tool_response": tab_context(tabs)},
            )
            assert after.returncode == 0, after.stderr
        return before

    def open_tab(self) -> None:
        assert allowed(self.call("tabs_context_mcp", {"createIfEmpty": True}, [(BLANK_TAB, "")]))
        assert allowed(
            self.call("tabs_create_mcp", tabs=[(BLANK_TAB, ""), (AGENT_TAB, "chrome://newtab/")])
        )


def tab_context(tabs: Tabs) -> list[dict[str, str]]:
    """A recorded Claude in Chrome answer: its tab group as JSON, then as text."""
    listed = [
        {"tabId": i, "title": "Nouvel onglet", "url": url or "about:blank"} for i, url in tabs
    ]
    return [
        {"type": "text", "text": json.dumps({"availableTabs": listed, "tabGroupId": 7})},
        {"type": "text", "text": "\n\nTab Context:\n- Available tabs:\n"},
    ]


def allowed(result: subprocess.CompletedProcess[str]) -> bool:
    assert result.returncode in (0, 2), result.stderr
    return result.returncode == 0


@pytest.fixture
def agent(tmp_path: Path) -> Agent:
    return Agent(tmp_path)


def test_the_settings_hook_every_claude_in_chrome_call_and_only_those(agent: Agent) -> None:
    assert json.loads(agent.settings_path.read_text()) == agent.settings
    for name in ("navigate", "computer", "tabs_create_mcp", "browser_batch", "switch_browser"):
        assert agent.hook("PreToolUse", CHROME + name) is not None
    assert agent.hook("PreToolUse", "Bash") is None
    assert allowed(agent.call("tabs_context_mcp", {"createIfEmpty": True}, [(BLANK_TAB, "")]))


def test_the_agent_may_open_one_tab_and_no_second(agent: Agent) -> None:
    agent.open_tab()

    second = agent.call("tabs_create_mcp", tabs=[(AGENT_TAB, FORM), (OTHER_TAB, "")])

    assert not allowed(second)
    assert str(AGENT_TAB) in second.stderr


def test_two_tabs_opened_at_once_let_only_one_through(agent: Agent) -> None:
    assert allowed(agent.call("tabs_context_mcp", {}, [(BLANK_TAB, "")]))
    command = agent.hook("PreToolUse", CHROME + "tabs_create_mcp")
    assert command is not None
    payload = json.dumps(
        {"hook_event_name": "PreToolUse", "tool_name": CHROME + "tabs_create_mcp", "tool_input": {}}
    )
    runs = [
        subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(4)
    ]
    for run in runs:
        run.communicate(payload, timeout=30)

    assert sorted(run.returncode for run in runs) == [0, 2, 2, 2]


def test_a_failed_tab_creation_may_be_retried(agent: Agent) -> None:
    assert allowed(agent.call("tabs_context_mcp", {}, [(BLANK_TAB, "")]))
    assert allowed(agent.call("tabs_create_mcp"))
    failure = agent.run("PostToolUseFailure", CHROME + "tabs_create_mcp", {"tool_input": {}})
    assert failure.returncode == 0, failure.stderr

    assert allowed(
        agent.call("tabs_create_mcp", tabs=[(BLANK_TAB, ""), (AGENT_TAB, "chrome://newtab/")])
    )
    assert allowed(agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB}))
    agent.run("PostToolUseFailure", CHROME + "tabs_create_mcp", {"tool_input": {}})
    assert not allowed(agent.call("tabs_create_mcp"))  # a failure later changes nothing


def test_a_call_on_another_tab_or_on_none_is_refused_naming_the_agents_tab(agent: Agent) -> None:
    agent.open_tab()

    assert allowed(agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB}))
    assert allowed(agent.call("computer", {"action": "screenshot", "tabId": AGENT_TAB}))
    refused = [
        agent.call("computer", {"action": "screenshot", "tabId": BLANK_TAB}),
        agent.call("navigate", {"url": FORM, "tabId": OTHER_TAB}),
        agent.call("navigate", {"url": FORM}),
        agent.call("read_page", {"tabId": str(AGENT_TAB)}),
        agent.call("switch_browser"),
        agent.call(
            "browser_batch",
            {"actions": [{"name": "get_page_text", "input": {"tabId": AGENT_TAB}}]},
        ),
    ]
    for result in refused:
        assert not allowed(result)
        assert f"tab {AGENT_TAB}" in result.stderr


def test_no_call_on_a_tab_passes_before_the_agent_opened_its_own(agent: Agent) -> None:
    assert allowed(agent.call("tabs_context_mcp", {"createIfEmpty": True}, [(BLANK_TAB, "")]))

    refused = agent.call("navigate", {"url": FORM, "tabId": BLANK_TAB})

    assert not allowed(refused)
    assert "tabs_create_mcp" in refused.stderr


def test_a_tab_the_hook_cannot_tell_apart_stays_refused(agent: Agent) -> None:
    assert allowed(agent.call("tabs_context_mcp", {}, [(BLANK_TAB, "")]))
    assert allowed(
        agent.call("tabs_create_mcp", tabs=[(BLANK_TAB, ""), (AGENT_TAB, ""), (OTHER_TAB, "")])
    )

    assert not allowed(agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB}))
    assert not allowed(agent.call("navigate", {"url": FORM, "tabId": OTHER_TAB}))


def test_a_tab_opened_before_any_tab_context_is_refused(agent: Agent) -> None:
    refused = agent.call("tabs_create_mcp", tabs=[(AGENT_TAB, "")])

    assert not allowed(refused)
    assert "tabs_context_mcp" in refused.stderr


def test_the_agents_tab_known_only_from_a_later_tab_context_is_its_own(agent: Agent) -> None:
    assert allowed(agent.call("tabs_context_mcp", {}, [(BLANK_TAB, "")]))
    assert allowed(agent.call("tabs_create_mcp"))  # an answer that lists no tab
    assert not allowed(agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB}))

    assert allowed(agent.call("tabs_context_mcp", {}, [(BLANK_TAB, ""), (AGENT_TAB, "")]))

    assert allowed(agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB}))


def test_a_navigation_off_the_forms_host_is_refused(agent: Agent) -> None:
    agent.open_tab()

    for url in (FORM, "jobs.lever.co/brindille-logistique/4f2a/apply", "back", "forward"):
        assert allowed(agent.call("navigate", {"url": url, "tabId": AGENT_TAB})), url
    for url in (
        OFFER,
        "https://lever.co/",
        "https://jobs.lever.co.example.org/apply",
        "javascript:document.forms[0].submit()",
        "file:///etc/hosts",
        "//example.org/",
    ):
        refused = agent.call("navigate", {"url": url, "tabId": AGENT_TAB})
        assert not allowed(refused), url
        assert "jobs.lever.co" in refused.stderr


@pytest.mark.parametrize("offer", [LINKEDIN, JOBTEASER])
def test_a_linkedin_or_jobteaser_offer_allows_its_page_and_postuler_target(
    tmp_path: Path, offer: str
) -> None:
    no_form = Agent(tmp_path / "no-form", form_url=None, offer_url=offer)
    no_form.open_tab()
    employer = Agent(tmp_path / "employer", form_url=EMPLOYER_FORM, offer_url=offer)
    employer.open_tab()

    assert allowed(no_form.call("navigate", {"url": offer, "tabId": AGENT_TAB}))
    assert not allowed(no_form.call("navigate", {"url": EMPLOYER_FORM, "tabId": AGENT_TAB}))
    for url in (offer, EMPLOYER_FORM):
        assert allowed(employer.call("navigate", {"url": url, "tabId": AGENT_TAB})), url
    with pytest.raises(ValueError):  # another site's offer page is never allowed
        hook_settings(tmp_path / "board", None, OFFER)


def test_only_the_blank_tab_of_a_new_group_may_be_closed(agent: Agent) -> None:
    assert allowed(
        agent.call("tabs_context_mcp", {}, [(BLANK_TAB, "chrome://newtab/"), (OTHER_TAB, OFFER)])
    )
    assert allowed(
        agent.call("tabs_create_mcp", tabs=[(BLANK_TAB, ""), (OTHER_TAB, OFFER), (AGENT_TAB, "")])
    )

    for tab in (AGENT_TAB, OTHER_TAB, 999):
        assert not allowed(agent.call("tabs_close_mcp", {"tabId": tab})), tab
    assert allowed(agent.call("tabs_close_mcp", {"tabId": BLANK_TAB}))


def test_an_unreadable_call_or_state_is_refused_and_moves_nothing(agent: Agent) -> None:
    agent.open_tab()
    command = agent.hook("PreToolUse", CHROME + "navigate")
    assert command is not None
    state = Path(command[-1])
    kept = state.read_text()

    garbled = subprocess.run(command, input="{not json", capture_output=True, text=True)

    assert garbled.returncode == 2
    assert "tab guard" in garbled.stderr
    assert state.read_text() == kept
    assert allowed(agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB}))

    state.write_text("{broken")
    refused = agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB})
    assert not allowed(refused)
    assert "tab guard" in refused.stderr
