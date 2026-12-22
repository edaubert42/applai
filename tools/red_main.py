"""Open one issue when CI or Frontend is red on main (ADR 0022).

Run by .github/workflows/red-main.yml, one run at a time. While that issue, found by its label, is
open, another red run opens none. The owner labels it `ready-for-agent`; until main is green, only
the PR that closes it merges itself (tools/auto_merge.py).

Usage: RUN_NAME=... RUN_URL=... RUN_SHA=... python3 tools/red_main.py
"""

import os
import subprocess
import sys
from collections.abc import Mapping

from lesson import Run, gh_json

LABEL = "red-main"
BODY = """{name} failed on `main` at {sha}: {url}

Until the latest CI and Frontend runs on `main` are green, only the PR that closes this issue \
merges itself. Label it `ready-for-agent` to have it built. If the failure is a flaky one, run the \
failed jobs again and close this issue.

## What to build

Read why the run failed and repair `main`, never by skipping or loosening the check.

## Acceptance criteria

- [ ] The step that failed passes, with the cause named in the PR.

## Blocked by

None.
"""


def main(run: Run = subprocess.run, env: Mapping[str, str] = os.environ) -> int:
    name, url, sha = env["RUN_NAME"], env["RUN_URL"], env["RUN_SHA"]
    opened = ("--label", LABEL, "--state", "open", "--json", "number")
    create = ["gh", "issue", "create", "--title", f"CI: {name} is red on main", "--label", LABEL]
    try:
        if issues := gh_json(run, "issue", "list", *opened):
            print(f"No issue opened: #{issues[0]['number']} is open.")
            return 0
        body = BODY.format(name=name, url=url, sha=sha)
        done = run([*create, "--body-file", "-"], input=body, capture_output=True, text=True)
        done.check_returncode()
    except subprocess.CalledProcessError as error:
        print(f"No issue opened: gh failed: {error.stderr}".strip())
        return 1
    print(f"Opened {done.stdout.strip()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
