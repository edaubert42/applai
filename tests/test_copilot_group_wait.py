"""A copilot agent waits for the candidate's tab to join its tab group (#1372): once its hook
told applAI the group, tabs_context_mcp waits until the extension took it with the locks, once a
minute at the latest, then answers. The real hook in its own process, the real applAI; Chrome is
recorded."""

import json
import subprocess
import time
from pathlib import Path
from typing import Any

import chrome_hook_agent as ch
import pytest
from chrome_hook_agent import applai as applai  # fixture
from copilot_tab_hook import CLICK, TAB, working_agent

CONTEXT = f"{ch.CHROME}tabs_context_mcp"
ALONE = [(ch.BLANK_TAB, "")]
JOINED = [*ALONE, (TAB, ch.FORM)]


def _asks_again(agent: ch.Agent) -> subprocess.Popen[str]:
    """The agent's next tabs_context_mcp, its hook left running."""
    command = agent.hook("PreToolUse", CONTEXT)
    assert command is not None
    pipes: dict[str, Any] = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.PIPE)
    asked = subprocess.Popen(command, text=True, **pipes)
    assert asked.stdin is not None
    call: dict[str, Any] = {
        "hook_event_name": "PreToolUse",
        "tool_name": CONTEXT,
        "tool_input": {},
    }
    asked.stdin.write(json.dumps(call))
    asked.stdin.close()
    return asked


def _still_waits(asked: subprocess.Popen[str]) -> bool:
    try:
        asked.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        return True
    return False


def _output(asked: subprocess.Popen[str]) -> tuple[int, str, str]:
    code = asked.wait(timeout=20)
    assert asked.stdout is not None and asked.stderr is not None
    return code, asked.stdout.read(), asked.stderr.read()


def test_the_agent_waits_until_the_extension_took_its_group_then_acts_in_the_tab(
    tmp_path: Path, applai: ch.Applai
) -> None:
    agent = working_agent(tmp_path / "run", applai)
    applai.locks()  # the extension asked before the group was known: that one moves no tab
    assert ch.allowed(agent.call("tabs_context_mcp", {"createIfEmpty": True}, ALONE))

    asked = _asks_again(agent)
    assert _still_waits(asked)
    applai.locks()  # the minute's ask: the extension moves the tab
    assert _output(asked)[0] == 0
    answer: dict[str, Any] = {"tool_input": {}, "tool_response": ch.tab_context(JOINED)}
    assert agent.run("PostToolUse", CONTEXT, answer).returncode == 0

    applai.lock("/set", tab=TAB)
    assert ch.allowed(agent.call("computer", CLICK))


def _told(agent: ch.Agent, tabs: ch.Tabs) -> str:
    """What the hook tells the agent once Chrome answered its tabs_context_mcp with tabs."""
    answer: dict[str, Any] = {"tool_input": {}, "tool_response": ch.tab_context(tabs)}
    done = agent.run("PostToolUse", CONTEXT, answer)
    assert done.returncode == 0, done.stderr
    if not done.stdout:
        return ""
    told = json.loads(done.stdout)["hookSpecificOutput"]
    assert told["hookEventName"] == "PostToolUse"
    return told["additionalContext"]


def test_a_tab_slow_to_move_is_asked_for_again_until_chrome_lists_it(
    tmp_path: Path, applai: ch.Applai
) -> None:
    agent = working_agent(tmp_path / "run", applai)
    assert _output(_asks_again(agent))[0] == 0
    assert "call tabs_context_mcp again" in _told(agent, ALONE)

    applai.locks()  # taken, but the extension still runs its script in slow tabs
    for _ in range(2):
        assert _output(_asks_again(agent))[0] == 0
        assert "call tabs_context_mcp again" in _told(agent, ALONE)
        assert not ch.allowed(agent.call("find", {"query": "Nom", "tabId": TAB}))

    assert _output(_asks_again(agent))[0] == 0
    assert _told(agent, JOINED) == ""  # Chrome lists it: nothing left to wait for
    assert ch.allowed(agent.call("navigate", {"url": ch.FORM, "tabId": TAB}))


def test_a_tab_that_never_joins_ends_the_wait_once_and_no_call_acts_in_it(
    tmp_path: Path, applai: ch.Applai
) -> None:
    agent = working_agent(tmp_path / "run", applai)
    agent.edit_state(group_within_s=4)
    assert ch.allowed(agent.call("tabs_context_mcp", {"createIfEmpty": True}, ALONE))

    asked = _asks_again(agent)
    assert _still_waits(asked)
    assert _output(asked)[0] == 0  # answered without the tab: the agent ends chrome_not_connected
    start = time.monotonic()
    assert ch.allowed(agent.call("tabs_context_mcp", {}, ALONE))
    assert time.monotonic() - start < 4  # the wait counts from the group, not from each call
    assert _told(agent, ALONE) == ""  # no longer asked for again
    assert not ch.allowed(agent.call("computer", CLICK))


@pytest.mark.parametrize("taken", [False, True])
def test_no_other_call_passes_nor_waits_while_the_tab_is_not_listed_in_the_group(
    tmp_path: Path, applai: ch.Applai, taken: bool
) -> None:
    agent = working_agent(tmp_path / "run", applai)
    assert ch.allowed(agent.call("tabs_context_mcp", {"createIfEmpty": True}, ALONE))
    applai.lock("/set", tab=TAB)
    if taken:
        applai.locks()

    for name, tool_input in (
        ("computer", CLICK),
        ("computer", {"action": "type", "text": "Jeanne", "tabId": TAB}),
        ("computer", {"action": "wait", "duration": 5, "tabId": TAB}),
        ("navigate", {"url": ch.FORM, "tabId": TAB}),
        ("find", {"query": "Nom", "tabId": TAB}),
        ("find", {"query": "Nom", "tabId": ch.OTHER_TAB}),
    ):
        refused = agent.call(name, tool_input)
        assert not ch.allowed(refused), (name, tool_input)
        if tool_input["tabId"] == TAB:
            assert "call tabs_context_mcp, which waits for it" in refused.stderr


def test_the_tab_closed_during_the_wait_stops_the_agent(tmp_path: Path, applai: ch.Applai) -> None:
    agent = working_agent(tmp_path / "run", applai)
    assert ch.allowed(agent.call("tabs_context_mcp", {"createIfEmpty": True}, ALONE))

    asked = _asks_again(agent)
    assert _still_waits(asked)
    applai.lock("/failure", tab=TAB)

    code, out, _ = _output(asked)
    assert (code, json.loads(out)["continue"]) == (0, False)
    assert applai.stored() == ("answers_checked", "fill_lock_failed")


def test_applai_stopped_during_the_wait_refuses_the_call_and_a_retry_waits_again(
    tmp_path: Path, applai: ch.Applai
) -> None:
    agent = working_agent(tmp_path / "run", applai)
    assert ch.allowed(agent.call("tabs_context_mcp", {"createIfEmpty": True}, ALONE))
    agent.edit_state(applai="http://127.0.0.1:9")  # nothing listens there

    code, _, refused = _output(_asks_again(agent))
    assert code == 2 and "applAI" in refused

    agent.edit_state(applai=applai.url)
    asked = _asks_again(agent)
    assert _still_waits(asked)
    applai.locks()
    assert _output(asked)[0] == 0


def test_a_second_run_waits_for_its_own_group_not_the_one_the_run_before_had_taken(
    tmp_path: Path, applai: ch.Applai
) -> None:
    first = working_agent(tmp_path / "first", applai)
    assert ch.allowed(first.call("tabs_context_mcp", {"createIfEmpty": True}, ALONE))
    applai.locks()
    assert ch.allowed(first.call("tabs_context_mcp", {}, ALONE))  # its run then ends

    second = working_agent(tmp_path / "second", applai)  # « Réessayer »
    assert ch.allowed(second.call("tabs_context_mcp", {"createIfEmpty": True}, ALONE))
    asked = _asks_again(second)
    assert _still_waits(asked)
    applai.locks()
    assert _output(asked)[0] == 0
