"""The Claude Code hook that holds a filling agent to its one tab and its form's site (ADR 0011).

applAI passes it to every `claude -p --chrome` through a settings file (applai.chrome.settings).
It runs as `python -I -m applai.chrome.hook <state file>` before each Claude in Chrome call
(PreToolUse) and after each that lists the tab group or may take a screenshot (PostToolUse). It
imports only the standard library, so it starts fast.

Before a call: tabs_context_mcp passes; tabs_create_mcp passes once, after a tab context;
tabs_close_mcp passes only for a blank tab listed before the agent opened its own (the one Claude
in Chrome opens with a new tab group). Any other call passes only with the agent's tab as its
tabId (browser_batch has none); a navigate's url must be on an allowed host, or back or forward.
An upload (a tool named so, or a call with paths) passes only when its paths are all among those
the run was given (applai.chrome.settings); one without paths, as upload_image, is refused, and a
run given none refuses every upload. After a tabs_create_mcp that failed (PostToolUseFailure), the
agent may call it again.

After a call, the tabs it lists ({"availableTabs": [...]} in a text of its answer) are recorded.
The agent's tab is the one tab listed after its tabs_create_mcp and not before; two new tabs are
not told apart, so the agent's tab stays unknown and every call on a tab is refused. After a
computer screenshot in the agent's tab, the PNG or JPEG of its answer is written next to the
state file as screenshot-0001.jpeg, then 0002, and so on: the last one has the highest number.

The send lock (ADR 0011): once its agent's tab is known, the hook posts it to applAI for the
application, where the extension finds it and locks it against sending. Until applAI has it,
every call is refused, and the post tried again on the next one. Then each call asks applAI: a
call on the tab other than navigate waits up to lock_within_s for the extension to report the
lock set, then is refused (« wait »); a lock that failed stops the agent ({"continue": false});
past final validation, every call is refused.

On copilot the agent's tab is the candidate's, which the extension moves into the agent's group
as it asks for the locks, once a minute at the latest. Until a tabs_context_mcp lists it there,
every other call is refused; tabs_context_mcp waits, up to group_within_s after applAI was told
the group, until the extension asked. Its ask is no proof of the move: while Chrome's answer does
not list the tab, the agent is told to call tabs_context_mcp again.

A refusal exits 2 with its reason on stderr, which Claude Code shows to the agent instead of
running the call. Anything unreadable (the call, the state file, applAI's answer) refuses too,
and a refused call changes nothing but the record that applAI has the tab, and the last refusal
(refused), which applAI reads once the run ends (applai.texts.form_reader). The state file is
locked while a hook runs, as hooks may run at once.
"""

import base64
import fcntl
import json
import sys
import time
import urllib.request
from collections.abc import Generator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import IO, Any, cast
from urllib.parse import urlsplit

PREFIX = "mcp__claude-in-chrome__"
BLANK_URLS = {"about:blank", "chrome://newtab/"}  # as Claude Code itself tells a blank tab
REFUSED = 2
LOCK_WITHIN_S = 30  # the extension asks for locks as the tab loads, and once a minute
GROUP_WITHIN_S = 75  # a minute at most until the extension asks, and its move
GROUP_SETTLES_S = 2  # from the extension's ask to the tab's move into the group
APPLAI_WITHIN_S = 5  # one request to applAI
_UNLOCKED_CALLS = ("navigate", "tabs_context_mcp", "tabs_close_mcp")  # nothing clicked or typed
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # applAI is local


class Refused(Exception):
    """A call the agent may not make; its message is shown to the agent."""


class Stopped(Exception):
    """The agent's tab could not be locked against sending: the agent stops."""


def new_state(
    hosts: list[str],
    application_id: int,
    applai: str,
    uploads: list[str],
    copilot_tab_id: int | None = None,
) -> dict[str, Any]:
    """The state of an agent run that has not listed its tab group yet."""
    copilot = copilot_tab_id is not None
    return {
        "hosts": hosts,
        "uploads": uploads,  # the paths of the files the agent may upload, none for the reader
        "screenshots": 0,  # kept so far in the run's directory
        "context_seen": False,
        "created": copilot,
        "before": [],  # the tabs listed before the agent opened its own
        "blank": [],  # those of them that were blank
        "tab": copilot_tab_id,
        "copilot": copilot, "tab_listed": False, "group_tab": None, "group_posted_at": None,
        "application_id": application_id,
        "applai": applai,  # applAI's address
        "posted": False,  # applAI has the agent's tab
        "lock_within_s": LOCK_WITHIN_S, "group_within_s": GROUP_WITHIN_S,
    }  # fmt: skip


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
    """Refuse a Claude in Chrome call the agent may not make, or stop the agent; record the one
    tab it opens."""
    _check_tab(state, name, tool_input)
    if state["tab"] is not None:
        _ensure_posted(state)
        _wait_lock(state, name, _post_group(state))


def _applai(state: dict[str, Any], path: str = "", body: object = None) -> Any:
    """applAI's answer about the application's lock, None for an empty one; raises on a failure."""
    url = f"{state['applai']}/api/browser/locks/{int(state['application_id'])}{path}"
    data = None if body is None else json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    request = urllib.request.Request(url, data=data, headers=headers)
    with _OPENER.open(request, timeout=APPLAI_WITHIN_S) as response:
        return json.load(response) if response.status == 200 else None


def _post_tab(state: dict[str, Any]) -> None:
    if not state["posted"]:
        _applai(state, body={"tab_id": state["tab"]})
        state["posted"] = True


def _post_group(state: dict[str, Any]) -> bool:
    """Post a copilot run's blank tab if still unposted; whether posting failed."""
    skip = not state.get("copilot") or state.get("tab_listed") or state.get("group_posted_at")
    if skip or state.get("group_tab") is None:
        return False
    try:
        _applai(state, "/group", body={"tab_id": state["group_tab"]})
        state["group_posted_at"] = time.time()
    except Exception:
        return True
    return False


def _ensure_posted(state: dict[str, Any]) -> None:
    try:
        _post_tab(state)
    except Exception:
        status = None
        if state.get("copilot"):
            with suppress(Exception):
                status = cast(dict[str, Any], _applai(state))["status"]
        if status == "failed":
            raise Stopped(f"Your tab {state['tab']} could not be locked: stop now.") from None
        raise Refused("applAI could not be told your tab yet: try again in a moment.") from None


def _joining(state: dict[str, Any]) -> bool:
    """Whether copilot's tab, not listed in the agent's group yet, may still join it."""
    posted_at = state.get("group_posted_at")
    if not state.get("copilot") or state.get("tab_listed") or posted_at is None:
        return False
    return time.time() < posted_at + float(state["group_within_s"])


def _wait_lock(state: dict[str, Any], name: str, group_failed: bool = False) -> None:
    """Let a call through once applAI reports the tab locked (or for non-clicking calls) and
    below final validation; runs outside the state lock so parallel calls do not queue. Copilot's
    tab not listed in the group yet: only tabs_context_mcp, once the extension took the group."""
    tab = state["tab"]
    deadline = time.monotonic() + float(state["lock_within_s"])
    while True:
        try:
            lock = cast(dict[str, Any], _applai(state))
            status, locked = lock["status"], lock["tab_id"] == tab
        except Exception:
            raise Refused("applAI could not say whether your tab is locked: refused.") from None
        if status == "failed":
            raise Stopped(f"Your tab {tab} could not be locked against sending: stop now.")
        if status == "lifted":
            raise Refused("This application passed final validation: act no more in its form.")
        if state.get("copilot") and not state.get("tab_listed"):
            if name != "tabs_context_mcp":
                raise Refused(
                    f"Your tab {tab} is not in the group yet: "
                    "call tabs_context_mcp, which waits for it."
                )
            if group_failed:
                raise Refused("applAI could not be told your tab group yet: try again.")
            if not _joining(state):
                return
            if lock.get("group_taken"):
                time.sleep(GROUP_SETTLES_S)
                return
            time.sleep(0.5)
            continue
        if name in _UNLOCKED_CALLS or (status == "set" and locked):
            return
        if time.monotonic() >= deadline:
            raise Refused(f"Your tab {tab} is not locked against sending yet: wait, then retry.")
        time.sleep(0.5)


def _check_tab(state: dict[str, Any], name: str, tool_input: dict[str, Any]) -> None:
    tab = state["tab"]
    mine = f" {tab}" if tab is not None else ""
    if name == "tabs_context_mcp":
        return
    if name == "tabs_create_mcp":
        if state.get("copilot"):
            raise Refused(f"Act only in your tab {tab}: never open another tab.")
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
    if "upload" in name or "paths" in tool_input:
        _check_upload(tool_input.get("paths"), state["uploads"])


def _check_upload(paths: object, uploads: list[str]) -> None:
    """Refuse an upload of any file but those the run was given, or one without paths."""
    if not uploads:
        raise Refused("You attach no file in this run: upload nothing.")
    allowed = ", ".join(Path(path).name for path in uploads)
    listed = cast(list[object], paths) if isinstance(paths, list) else []
    if not listed or any(path not in uploads for path in listed):
        raise Refused(f"Attach only {allowed}, with the paths you were given: refused.")


_IMAGES: dict[object, tuple[str, bytes]] = {  # the screenshots kept, with how their bytes start
    "image/png": ("png", b"\x89PNG\r\n\x1a\n"),
    "image/jpeg": ("jpeg", b"\xff\xd8\xff"),
}


def _image(response: object) -> tuple[str, bytes] | None:
    """The extension and bytes of the last image a Claude in Chrome answer holds, in the MCP
    shape ({"data", "mimeType"}) or the API's ({"source": {"data", "media_type"}}), or None."""
    if isinstance(response, list):
        found = [_image(block) for block in cast(list[object], response)]
        return next((image for image in reversed(found) if image is not None), None)
    if not isinstance(response, dict):
        return None
    block = cast(dict[str, Any], response)
    if block.get("type") != "image":
        return _image(block.get("content"))
    source = block.get("source", block)
    if not isinstance(source, dict):
        return None
    source = cast(dict[str, Any], source)
    try:
        extension, start = _IMAGES[source.get("media_type", source.get("mimeType"))]
        data = base64.b64decode(source["data"], validate=True)
    except (KeyError, TypeError, ValueError):
        return None
    return (extension, data) if data.startswith(start) else None


def keep_screenshot(
    state: dict[str, Any], directory: Path, tool_input: dict[str, Any], response: object
) -> None:
    """Write the image of a screenshot taken in the agent's tab to directory, numbered."""
    tab_id = tool_input.get("tabId")
    if tool_input.get("action") != "screenshot" or not _is_tab(tab_id) or tab_id != state["tab"]:
        return
    image = _image(response)
    if image is None:
        return
    state["screenshots"] += 1
    (directory / f"screenshot-{state['screenshots']:04d}.{image[0]}").write_bytes(image[1])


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
        entries = [
            cast(dict[str, Any], e) for e in cast(list[object], listed) if isinstance(e, dict)
        ]
        return [
            (e["tabId"], e["url"])
            for e in entries
            if _is_tab(e.get("tabId")) and isinstance(e.get("url"), str)
        ]
    text = answer.get("text")
    return _listed_tabs(text if isinstance(text, str) else answer.get("content"))


def record(state: dict[str, Any], response: object) -> None:
    """Record the tabs a tab context or tabs_create_mcp lists; find the agent's tab in them."""
    tabs = _listed_tabs(response)
    if tabs is None:
        return
    if state.get("copilot"):
        state["context_seen"], tab = True, state["tab"]
        blanks = [i for i, url in tabs if url in BLANK_URLS and i != tab]
        state["blank"] = sorted({*state["blank"], *blanks})
        if any(i == tab for i, _ in tabs):
            state["tab_listed"] = True
            return
        if not state["tab_listed"]:
            if state["group_tab"] is None:
                others = [i for i, _ in tabs if i != tab]
                state["group_tab"] = blanks[0] if blanks else (others[0] if others else None)
            _post_group(state)  # retried on the next PreToolUse if posting failed
        return
    if not state["created"]:
        state["context_seen"] = True
        state["before"] = sorted({*state["before"], *(i for i, _ in tabs)})
        state["blank"] = sorted({*state["blank"], *(i for i, url in tabs if url in BLANK_URLS)})
    elif state["tab"] is None:
        new = {i for i, _ in tabs} - set(state["before"])
        if len(new) == 1:
            state["tab"] = new.pop()
            with suppress(Exception):  # posted again before the next call passes
                _post_tab(state)


@contextmanager
def _state(path: Path) -> Generator[dict[str, Any]]:
    """The run's state, locked; written back when the block ends without an error, or with a
    refusal: applAI may have the tab by then, and is never told it twice (that unsets its lock)."""
    with path.open("r+", encoding="utf-8") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        read = json.load(file)
        if not isinstance(read, dict):
            raise ValueError("the state file holds no object")
        state = cast(dict[str, Any], read)
        try:
            yield state
        except (Refused, Stopped):
            _write(file, state)
            raise
        _write(file, state)


def _write(file: IO[str], state: object) -> None:
    file.seek(0)
    file.truncate()
    json.dump(state, file)


def _keep_refusal(args: list[str], refusal: str) -> None:
    """Record the last refusal in the run's state, which applAI reads once the run ends; a state
    that cannot be read keeps none."""
    with suppress(Exception), _state(Path(args[0])) as state:
        state["refused"] = refusal


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        call = json.loads(sys.stdin.read())
        event, tool, tool_input = call["hook_event_name"], call["tool_name"], call["tool_input"]
        if not isinstance(tool, str) or not isinstance(tool_input, dict):
            raise ValueError("a call without a tool name or input")
        if not tool.startswith(PREFIX):
            return 0
        wait_for: tuple[dict[str, Any], str, bool] | None = None
        joining: int | None = None  # the tab the agent is to ask for again
        with _state(Path(args[0])) as state:
            if event == "PreToolUse":
                name = tool.removeprefix(PREFIX)
                _check_tab(state, name, cast(dict[str, Any], tool_input))
                if state["tab"] is not None:
                    _ensure_posted(state)
                    group_failed = _post_group(state)
                    wait_for = (dict(state), name, group_failed)
            elif event == "PostToolUse" and tool == f"{PREFIX}computer":
                directory = Path(args[0]).parent
                screenshot = cast(dict[str, Any], tool_input)
                keep_screenshot(state, directory, screenshot, call.get("tool_response"))
            elif event == "PostToolUse":
                record(state, call.get("tool_response"))
                joining = state["tab"] if _joining(state) else None
            elif event == "PostToolUseFailure":
                state["created"] = state["tab"] is not None  # a failed create may be retried
            else:
                raise ValueError(f"an event this hook does not handle: {event!r}")
        if wait_for is not None:
            _wait_lock(*wait_for)
        if joining is not None:
            told = f"Your tab {joining} is not in the group yet: call tabs_context_mcp again, "
            told += "which waits for it, until it lists your tab."
            output = {"hookEventName": "PostToolUse", "additionalContext": told}
            print(json.dumps({"hookSpecificOutput": output}))
    except Refused as refusal:
        _keep_refusal(args, str(refusal))
        print(refusal, file=sys.stderr)
        return REFUSED
    except Stopped as stop:  # the call is denied, and Claude Code stops the agent
        reason = str(stop)
        decision = {"hookEventName": "PreToolUse", "permissionDecision": "deny"}
        decision["permissionDecisionReason"] = reason
        print(json.dumps({"continue": False, "stopReason": reason, "hookSpecificOutput": decision}))
        return 0
    except Exception as error:
        name = type(error).__name__
        print(f"The tab guard could not read this call ({name}): refused.", file=sys.stderr)
        return REFUSED
    return 0


if __name__ == "__main__":
    sys.exit(main())
