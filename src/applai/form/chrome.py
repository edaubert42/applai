"""Claude in Chrome for the agents that act on a form in the candidate's Chrome (ADR 0011).

hook_settings writes, in a directory of one agent run, the file applAI passes to
`claude -p --chrome --settings`: it runs the hook applai.form.chrome_hook before every Claude in
Chrome call and after each that lists the tab group or may take a screenshot, with that run's
state file, written anew. The agent may navigate only to its form's host and, for a LinkedIn or
JobTeaser offer or a form without URL (its « Postuler » opens it in the page), to its offer
page's host, where its « Postuler » is. The hook tells applAI, at
the address given by the caller, the tab the agent opens for its application, which the
extension locks against sending (applai.form.browser). It lets the agent upload only the files the
run was given, copied into WORKDIR / UPLOADS in its directory (a filling agent's CV and letter;
the form reader gets none), and keeps in its directory the screenshots the agent takes in its tab.
WORKDIR holds the copies alone: the CLI of a run that attaches a file works there, and its Read
tool reaches nothing else (applai.agents.AgentRunner.run_in_chrome).
"""

import json
import shlex
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlsplit

from applai.form.chrome_hook import PREFIX, new_state
from applai.watch.details import on_jobteaser, on_linkedin

STATE = "chrome-hook-state.json"  # the hook state's name in a run's directory
WORKDIR = "cwd"  # the CLI's working directory, in a run's: it holds UPLOADS alone
UPLOADS = "uploads"  # the directory, in WORKDIR, of the copies of the files it may attach


def _host(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"not a web page's URL: {url!r}")
    return parts.hostname


def allowed_hosts(form_url: str | None, offer_url: str, copilot: bool) -> list[str]:
    """The hosts a run may navigate to: its form's, and its offer page's for a copilot run, a
    LinkedIn or JobTeaser offer, or a form without URL. Raises ValueError for a URL that is not
    a web page's."""
    urls = [form_url] if form_url is not None else []
    if form_url is None or copilot or on_linkedin(offer_url) or on_jobteaser(offer_url):
        urls.append(offer_url)
    return sorted({_host(url) for url in urls})


def hook_settings(
    directory: Path,
    form_url: str | None,
    offer_url: str,
    application_id: int,
    applai: str,
    uploads: Sequence[tuple[Path, str]] = (),
    copilot_tab_id: int | None = None,
) -> Path:
    """Write the settings and hook state of a run for the application in directory; return the
    settings' path. uploads: the files the agent may attach with their served names, as
    applai.form.filling.file_path gives them; each is copied to directory / WORKDIR / UPLOADS / its
    name, whose absolute path is the one the agent is given for it. WORKDIR holds nothing else:
    the run may work there (applai.agents.AgentRunner.run_in_chrome)."""
    _host(applai)
    hosts = allowed_hosts(form_url, offer_url, copilot_tab_id is not None)
    directory.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    for source, name in uploads:
        if Path(name).name != name or not name.endswith((".pdf", ".jpg")):
            raise ValueError(f"not a served file's name (a PDF or the photo): {name!r}")
        (directory / WORKDIR / UPLOADS).mkdir(parents=True, exist_ok=True)
        target = directory.absolute() / WORKDIR / UPLOADS / name
        shutil.copyfile(source, target)
        paths.append(str(target))
    state = directory / STATE
    data = new_state(hosts, application_id, applai.rstrip("/"), paths, copilot_tab_id)
    state.write_text(json.dumps(data))
    command = shlex.join([sys.executable, "-I", "-m", "applai.form.chrome_hook", str(state)])
    hook = [{"type": "command", "command": command}]
    settings = directory / "chrome-settings.json"
    matchers = {
        "PreToolUse": ".*",
        "PostToolUse": "(tabs_(context|create)_mcp|computer)",
        "PostToolUseFailure": "tabs_create_mcp",
    }
    hooks = {e: [{"matcher": f"^{PREFIX}{m}$", "hooks": hook}] for e, m in matchers.items()}
    settings.write_text(json.dumps({"hooks": hooks}, indent=2))
    return settings
