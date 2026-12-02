"""The Claude Code hook that holds a filling agent to its one tab and its form's site (ADR 0011).

ApplAI passes it to every `claude -p --chrome` through a settings file (applai.chrome). It runs
as `python -I -m applai.chrome_hook <state file>` before each Claude in Chrome call (PreToolUse)
and after each that lists the tab group (PostToolUse). It imports only the standard library,
so it starts fast.

Before a call:
- tabs_context_mcp passes: it only lists the agent's tab group.
- tabs_create_mcp passes once, after a tab context: the agent opens one tab.
- tabs_close_mcp passes only for a blank tab listed before the agent opened its own: the one
  Claude in Chrome opens with a new tab group.
- Any other call passes only with the agent's tab as its tabId (browser_batch has none). A
  navigate's url must then be on an allowed host, or be back or forward in the tab's history.

After a tabs_create_mcp that failed (PostToolUseFailure), the agent may call it again.

After a call, the tabs it lists ({"availableTabs": [...]} in a text of its answer) are recorded.
The agent's tab is the one tab listed after its tabs_create_mcp and not before; two new tabs are
not told apart, so the agent's tab stays unknown and every call on a tab is refused.

A refusal exits 2 with its reason on stderr: Claude Code shows it to the agent instead of running
the call. Anything unreadable (the call, the state file) refuses too: an error never lets a call
through, and a refused call changes nothing. The state file is locked while a hook reads and
writes it, as Claude Code may run several hooks at once.
"""

import fcntl
import json
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

PREFIX = "mcp__claude-in-chrome__"
BLANK_URLS = {"about:blank", "chrome://newtab/"}  # as Claude Code itself tells a blank tab
REFUSED = 2


class Refused(Exception):
    """A call the agent may not make; its message is shown to the agent."""


def new_state(hosts: list[str]) -> dict[str, Any]:
    """The state of an agent run that has not listed its tab group yet."""
    return {
        "hosts": hosts,
        "context_seen": False,
        "created": False,
        "before": [],  # the tabs listed before the agent opened its own
        "blank": [],  # those of them that were blank
        "tab": None,
    }


def _is_tab(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_url(url: object, hosts: list[str]) -> None:
    if url in ("back", "forward"):
        return
    allowed = ", ".join(hosts)
    refused = Refused(f"Navigate only to {allowed}, never to another site: {url!r} is refused.")
    if not isinstance(url, str) or any(c.isspace() or c == "\\" or ord(c) < 32 for c in url):
        raise refused
    try:
        parts = urlsplit(url if "://" in url else f"https://{url}")
        parts.port  # noqa: B018 - an unreadable host or port is refused
    except ValueError:
        raise refused from None
    if parts.scheme not in ("http", "https") or "@" in parts.netloc or parts.hostname not in hosts:
        raise refused


def check(state: dict[str, Any], name: str, tool_input: dict[str, Any]) -> None:
    """Refuse a Claude in Chrome call the agent may not make; record the one tab it opens."""
    tab = state["tab"]
    mine = f" {tab}" if tab is not None else ""
    if name == "tabs_context_mcp":
        return
    if name == "tabs_create_mcp":
        if state["created"]:
            raise Refused(f"You already opened your tab{mine}: act only in it.")
        if not state["context_seen"]:
            raise Refused("Call tabs_context_mcp with createIfEmpty first, then tabs_create_mcp.")
        state["created"] = True
        return
    tab_id = tool_input.get("tabId")
    if name == "tabs_close_mcp":
        if _is_tab(tab_id) and tab_id in state["blank"] and tab_id != tab:
            return
        raise Refused(f"Close only the blank tab of a new tab group; keep your tab{mine} open.")
    if tab is None:
        if state["created"]:
            raise Refused("Your tab is not known yet: call tabs_context_mcp.")
        raise Refused("Open your tab with tabs_create_mcp first, after tabs_context_mcp.")
    if not _is_tab(tab_id) or tab_id != tab:
        raise Refused(f"Act only in your tab {tab}: give each call tabId {tab}, one at a time.")
    if name == "navigate":
        _check_url(tool_input.get("url"), state["hosts"])


def _listed_tabs(response: object) -> list[tuple[int, str]] | None:
    """The tabs a Claude in Chrome answer lists, or None when it lists none.

    Only a text block's top-level JSON counts: a page title holding JSON is not read as tabs.
    """
    if isinstance(response, str):
        try:
            response = json.loads(response)
        except ValueError:
            return None
        if not isinstance(response, dict):
            return None
    if isinstance(response, list):
        for block in cast(list[object], response):
            found = _listed_tabs(block)
            if found is not None:
                return found
        return None
    if not isinstance(response, dict):
        return None
    answer = cast(dict[str, object], response)
    listed = answer.get("availableTabs")
    if isinstance(listed, list):
        tabs: list[tuple[int, str]] = []
        for item in cast(list[object], listed):
            entry = cast(dict[str, object], item) if isinstance(item, dict) else {}
            tab_id, url = entry.get("tabId"), entry.get("url")
            if isinstance(tab_id, int) and _is_tab(tab_id) and isinstance(url, str):
                tabs.append((tab_id, url))
        return tabs
    text = answer.get("text")
    return _listed_tabs(text if isinstance(text, str) else answer.get("content"))


def record(state: dict[str, Any], response: object) -> None:
    """Record the tabs a tab context or tabs_create_mcp lists; find the agent's tab in them."""
    tabs = _listed_tabs(response)
    if tabs is None:
        return
    if not state["created"]:
        state["context_seen"] = True
        state["before"] = sorted({*state["before"], *(i for i, _ in tabs)})
        state["blank"] = sorted({*state["blank"], *(i for i, url in tabs if url in BLANK_URLS)})
    elif state["tab"] is None:
        new = {i for i, _ in tabs} - set(state["before"])
        if len(new) == 1:
            state["tab"] = new.pop()


@contextmanager
def _state(path: Path) -> Generator[dict[str, Any]]:
    """The run's state, locked; written back only when the block ends without an error."""
    with path.open("r+", encoding="utf-8") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        state = json.load(file)
        if not isinstance(state, dict):
            raise ValueError("the state file holds no object")
        yield cast(dict[str, Any], state)
        file.seek(0)
        file.truncate()
        json.dump(state, file)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        call = json.loads(sys.stdin.read())
        event, tool, tool_input = call["hook_event_name"], call["tool_name"], call["tool_input"]
        if not isinstance(tool, str) or not isinstance(tool_input, dict):
            raise ValueError("a call without a tool name or input")
        if not tool.startswith(PREFIX):
            return 0
        with _state(Path(args[0])) as state:
            if event == "PreToolUse":
                check(state, tool.removeprefix(PREFIX), cast(dict[str, Any], tool_input))
            elif event == "PostToolUse":
                record(state, call.get("tool_response"))
            elif event == "PostToolUseFailure":
                state["created"] = state["tab"] is not None  # a failed create may be retried
            else:
                raise ValueError(f"an event this hook does not handle: {event!r}")
    except Refused as refusal:
        print(refusal, file=sys.stderr)
        return REFUSED
    except Exception as error:
        name = type(error).__name__
        print(f"The tab guard could not read this call ({name}): refused.", file=sys.stderr)
        return REFUSED
    return 0


if __name__ == "__main__":
    sys.exit(main())
