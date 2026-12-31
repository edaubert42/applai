"""Open one issue when CI or Frontend is red on main, and start the coder on it (ADR 0022, 0029).

Run by .github/workflows/red-main.yml, one run at a time. While that issue, found by its label, is
open, another red run opens none: it only starts the coder whose start failed. One that started is
never started again here, as it may still build, or wait for answers, with no branch pushed. Until
main is green, only the PR that closes the issue merges itself (tools/auto_merge.py).

Usage: GITHUB_REPOSITORY_OWNER=... RUN_NAME=... RUN_URL=... RUN_SHA=... python3 tools/red_main.py
"""

import os
import subprocess
import sys
from collections.abc import Mapping

from blockers import READY, check
from blockers import RED_MAIN as LABEL
from lesson import Run, gh_json

CODER = "agent-coder.yml"
BODY = """{name} failed on `main` at {sha}: {url}

Until the latest CI and Frontend runs on `main` are green, only the PR that closes this issue \
merges itself. The coder starts on it alone.

## What to build

Read why the run failed (`gh run view {run} --log-failed`) and repair `main`, never by skipping or \
loosening the check. A flaky test is repaired too, even when it passes again.

## Acceptance criteria

- [ ] The step that failed passes, with the cause named in the PR.

## Blocked by

None.
"""


def _gh(run: Run, *args: str, **options: str) -> str:
    done = run(["gh", *args], capture_output=True, text=True, **options)
    done.check_returncode()
    return done.stdout.strip()


def _started(run: Run, number: str, opened: str) -> bool:
    """Whether a run of the coder, named after its issue, started from here or from the label.
    Each label put on any issue makes a run: only those since this one opened are read."""
    fields = ("--created", f">={opened}", "--limit", "1000", "--json", "displayTitle,conclusion")
    return any(
        r["displayTitle"].startswith(f"Coder on issue {number}:") and r["conclusion"] != "skipped"
        for event in ("workflow_dispatch", "issues")
        for r in gh_json(run, "run", "list", "--workflow", CODER, "--event", event, *fields)
    )


def main(run: Run = subprocess.run, env: Mapping[str, str] = os.environ) -> int:
    name, url, sha = env["RUN_NAME"], env["RUN_URL"], env["RUN_SHA"]
    opened = ("--label", LABEL, "--state", "open", "--json", "number,createdAt")
    create = ("--title", f"CI: {name} is red on main", "--label", LABEL, "--label", READY)
    failed = "No issue opened"
    try:
        if issues := gh_json(run, "issue", "list", *opened):
            number = str(issues[0]["number"])
            print(f"No issue opened: #{number} is open.")
            failed = f"Coder not started on #{number}"
            if _started(run, number, issues[0]["createdAt"]):
                print(f"{failed}: it started already")
                return 0
            reason = check(run, int(number), env["GITHUB_REPOSITORY_OWNER"])
            if reason != "ready":
                print(f"{failed}: {reason}")
                return 0
        else:
            body = BODY.format(name=name, url=url, sha=sha, run=url.rsplit("/", 1)[1])
            issue = _gh(run, "issue", "create", *create, "--body-file", "-", input=body)
            print(f"Opened {issue}")
            number = issue.rsplit("/", 1)[1]
            failed = f"Coder not started on #{number}"
        # GitHub starts no workflow from a label its own token puts.
        _gh(run, "workflow", "run", CODER, "-f", f"issue={number}")
    except subprocess.CalledProcessError as error:
        print(f"{failed}: gh failed: {error.stderr}".strip())
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
