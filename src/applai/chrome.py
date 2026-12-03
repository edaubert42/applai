"""Claude in Chrome for the agents that act on a form in the candidate's Chrome (ADR 0011).

hook_settings writes, in a directory of one agent run, the file ApplAI passes to
`claude -p --chrome --settings`: it runs the hook applai.chrome_hook before every Claude in
Chrome call and after each that lists the tab group, with that run's state file, written anew.
The agent may navigate only to its form's host and, for a LinkedIn or JobTeaser offer, to its
offer page's host, where its « Postuler » is. The hook tells ApplAI, at the address given by the
caller, the tab the agent opens for its application, which the extension locks against sending
(applai.browser).
"""

import json
import shlex
import sys
from pathlib import Path
from urllib.parse import urlsplit

from applai.chrome_hook import PREFIX, new_state
from applai.details import on_jobteaser, on_linkedin

STATE = "chrome-hook-state.json"  # the hook state's name in a run's directory


def _host(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"not a web page's URL: {url!r}")
    return parts.hostname


def hook_settings(
    directory: Path, form_url: str | None, offer_url: str, application_id: int, applai: str
) -> Path:
    """Write the settings and hook state of a run for the application in directory; return the
    settings' path."""
    _host(applai)
    urls = [form_url] if form_url is not None else []
    if on_linkedin(offer_url) or on_jobteaser(offer_url):
        urls.append(offer_url)
    if not urls:
        raise ValueError("a form without URL is reached only from a LinkedIn or JobTeaser offer")
    directory.mkdir(parents=True, exist_ok=True)
    state = directory / STATE
    hosts = sorted({_host(url) for url in urls})
    state.write_text(json.dumps(new_state(hosts, application_id, applai.rstrip("/"))))
    command = shlex.join([sys.executable, "-I", "-m", "applai.chrome_hook", str(state)])
    hook = [{"type": "command", "command": command}]
    settings = directory / "chrome-settings.json"
    matchers = {
        "PreToolUse": ".*",
        "PostToolUse": "tabs_(context|create)_mcp",
        "PostToolUseFailure": "tabs_create_mcp",
    }
    hooks = {e: [{"matcher": f"^{PREFIX}{m}$", "hooks": hook}] for e, m in matchers.items()}
    settings.write_text(json.dumps({"hooks": hooks}, indent=2))
    return settings
