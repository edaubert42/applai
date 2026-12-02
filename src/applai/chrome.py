"""Claude in Chrome for the agents that act on a form in the candidate's Chrome (ADR 0011).

hook_settings writes, in a directory of one agent run, the file ApplAI passes to
`claude -p --chrome --settings`: it runs the hook applai.chrome_hook before every Claude in
Chrome call and after each that lists the tab group, with that run's state file, written anew.
The agent may navigate only to its form's host and, for a LinkedIn or JobTeaser offer, to its
offer page's host, where its « Postuler » is.
"""

import json
import shlex
import sys
from pathlib import Path
from urllib.parse import urlsplit

from applai.chrome_hook import PREFIX, new_state
from applai.details import on_jobteaser, on_linkedin


def _host(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"not a web page's URL: {url!r}")
    return parts.hostname


def hook_settings(directory: Path, form_url: str | None, offer_url: str) -> Path:
    """Write the run's settings and hook state in directory; return the settings' path."""
    urls = [form_url] if form_url is not None else []
    if on_linkedin(offer_url) or on_jobteaser(offer_url):
        urls.append(offer_url)
    if not urls:
        raise ValueError("a form without URL is reached only from a LinkedIn or JobTeaser offer")
    directory.mkdir(parents=True, exist_ok=True)
    state = directory / "chrome-hook-state.json"
    state.write_text(json.dumps(new_state(sorted({_host(url) for url in urls}))))
    command = shlex.join([sys.executable, "-I", "-m", "applai.chrome_hook", str(state)])
    hook = [{"type": "command", "command": command}]
    settings = directory / "chrome-settings.json"
    settings.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [{"matcher": f"^{PREFIX}.*$", "hooks": hook}],
                    "PostToolUse": [
                        {"matcher": f"^{PREFIX}tabs_(context|create)_mcp$", "hooks": hook}
                    ],
                    "PostToolUseFailure": [
                        {"matcher": f"^{PREFIX}tabs_create_mcp$", "hooks": hook}
                    ],
                }
            },
            indent=2,
        )
    )
    return settings
