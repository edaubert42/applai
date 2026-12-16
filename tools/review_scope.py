"""Say what the reviewer reads: the whole PR, only what changed since its last review, or nothing.

`full`: no earlier review, or its commit is unknown. `skip`: no commit since (a run on a head
already reviewed, after a description edit), or only `Fix CI:` repairs and merges of main since
a `changes needed` verdict: none can fix its findings, and a second verdict would count one
failed review twice (ADR 0017). `delta`: anything else. After a `ready to merge` verdict that
includes `Fix CI:` repairs and merges of main, so the head gets the verdict it needs to merge
itself (ADR 0015).

The earlier review is the head of the latest successful reviewer run on the branch, this run
excepted: a failed run posted no verdict (tools/review_verdict.py), so it reviewed nothing (#835).

Usage: python tools/review_scope.py BRANCH RUN_ID HEAD PR   (prints previous= and mode= lines)
"""

import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from typing import Any

from questions import comments

Run = Callable[..., subprocess.CompletedProcess[str]]

AGENT = "claude[bot]"
VERDICT = "Verdict:"
CHANGES = "Verdict: changes needed"
CI_REPAIR = "Fix CI:"  # the fixer's own repair commits


def failed(thread: list[dict[str, Any]]) -> bool:
    """True when the reviewer's latest verdict on the PR asks for changes."""
    verdicts: list[str] = []
    for comment in thread:
        user: dict[str, Any] = comment.get("user") or {}  # None for a deleted account
        body = str(comment.get("body") or "")
        if user.get("login") == AGENT and body.startswith(VERDICT):
            verdicts.append(body)
    return bool(verdicts) and verdicts[-1].startswith(CHANGES)


def _repairs_only(previous: str, head: str) -> bool:
    """True when the PR's own commits since `previous` are all `Fix CI:` repairs."""
    # Every parent is followed: the review fix may sit on either side of the two fixers' merge.
    args = ["git", "log", "--no-merges", "--format=%s", f"{previous}..{head}"]
    log = subprocess.run([*args, "--not", "origin/main"], capture_output=True, text=True)
    return log.returncode == 0 and all(s.startswith(CI_REPAIR) for s in log.stdout.splitlines())


def scope(previous: str, head: str, failed: bool = False) -> str:
    """`failed`: the latest verdict asks for changes."""
    if not previous:
        return "full"
    log = subprocess.run(["git", "rev-list", f"{previous}..{head}"], capture_output=True, text=True)
    if log.returncode != 0:  # the reviewed commit is not in this history
        return "full"
    if not log.stdout.strip() or (failed and _repairs_only(previous, head)):
        return "skip"
    return "delta"


def previous(run: Run, branch: str, run_id: int) -> str:
    """The head of the latest successful reviewer run on the branch but this one, else ''."""
    args = ["gh", "run", "list", "--workflow", "agent-reviewer.yml", "--branch", branch, "--event",
            "pull_request", "--limit", "20", "--json", "databaseId,headSha,conclusion"]  # fmt: skip
    runs = json.loads(run(args, capture_output=True, text=True, check=True).stdout)
    ok = [r["headSha"] for r in runs if r["databaseId"] != run_id and r["conclusion"] == "success"]
    return ok[0] if ok else ""


def main(argv: Sequence[str] | None = None, run: Run = subprocess.run) -> int:
    branch, run_id, head, number = argv if argv is not None else sys.argv[1:]
    reviewed = previous(run, branch, int(run_id))
    mode = scope(reviewed, head, failed(comments(run, int(number))))
    print(f"previous={reviewed}\nmode={mode}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
