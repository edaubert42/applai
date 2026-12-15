"""Say what the reviewer reads: the whole PR, only what changed since its last review, or nothing.

`full`: no earlier review, or its commit is unknown. `skip`: no commit since (a run on a head
already reviewed, after a description edit). `delta`: anything else, `Fix CI:` repairs and
merges of main included, so the PR's head always gets a verdict (ADR 0015).

The earlier review is the head of the latest successful reviewer run on the branch, this run
excepted: a failed run posted no verdict (tools/review_verdict.py), so it reviewed nothing (#835).

Usage: python tools/review_scope.py BRANCH RUN_ID HEAD   (prints previous= and mode= lines)
"""

import json
import subprocess
import sys
from collections.abc import Callable, Sequence

Run = Callable[..., subprocess.CompletedProcess[str]]


def scope(previous: str, head: str) -> str:
    if not previous:
        return "full"
    log = subprocess.run(["git", "rev-list", f"{previous}..{head}"], capture_output=True, text=True)
    if log.returncode != 0:  # the reviewed commit is not in this history
        return "full"
    return "delta" if log.stdout.strip() else "skip"


def previous(run: Run, branch: str, run_id: int) -> str:
    """The head of the latest successful reviewer run on the branch but this one, else ''."""
    fields = ("--event", "pull_request", "--limit", "20", "--json", "databaseId,headSha,conclusion")
    listed = run(
        ["gh", "run", "list", "--workflow", "agent-reviewer.yml", "--branch", branch, *fields],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    runs = json.loads(listed.stdout)
    return next(
        (r["headSha"] for r in runs if r["databaseId"] != run_id and r["conclusion"] == "success"),
        "",
    )


def main(argv: Sequence[str] | None = None, run: Run = subprocess.run) -> int:
    branch, run_id, head = argv if argv is not None else sys.argv[1:]
    reviewed = previous(run, branch, int(run_id))
    print(f"previous={reviewed}")
    print(f"mode={scope(reviewed, head)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
