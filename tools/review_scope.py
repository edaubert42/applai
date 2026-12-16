"""Say what the reviewer reads: the whole PR, only what changed since its last review, or nothing.

`full`: no earlier review, or its commit is unknown. `skip`: no commit since (a run on a head
already reviewed, after a description edit), or only `Fix CI:` repairs and merges of main since
a `changes needed` verdict: none can fix its findings, and a second verdict would count one
failed review twice (ADR 0017). `delta`: anything else. After a `ready to merge` verdict that
includes `Fix CI:` repairs and merges of main, so the head gets the verdict it needs to merge
itself (ADR 0015).

The earlier review is the head of the latest successful reviewer run on the branch, this run
excepted: a failed run posted no verdict (tools/review_verdict.py), so it reviewed nothing (#835).
After a `changes needed` verdict it is the run that posted it: the runs since are green but
skipped their head, and the next delta must still hold the repairs they skipped.

Usage: python tools/review_scope.py BRANCH RUN_ID HEAD PR   (prints previous= and mode= lines)
"""

import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from questions import comments

Run = Callable[..., subprocess.CompletedProcess[str]]

AGENT = "claude[bot]"
VERDICT = "Verdict:"
CHANGES = "Verdict: changes needed"
CI_REPAIR = "Fix CI:"  # the fixer's own repair commits


def failed(thread: list[dict[str, Any]]) -> str:
    """When the reviewer's latest verdict on the PR asked for changes, else ''."""
    verdicts: list[dict[str, Any]] = []
    for comment in thread:
        user: dict[str, Any] = comment.get("user") or {}  # None for a deleted account
        if user.get("login") == AGENT and str(comment.get("body") or "").startswith(VERDICT):
            verdicts.append(comment)
    if not verdicts or not str(verdicts[-1]["body"]).startswith(CHANGES):
        return ""
    return str(verdicts[-1]["created_at"])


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


def previous(run: Run, branch: str, run_id: int, failed: str = "") -> str:
    """The head of the latest successful reviewer run on the branch but this one, else ''.

    `failed`: when the latest verdict asked for changes; only a run started before it counts.
    """
    args = ["gh", "run", "list", "--workflow", "agent-reviewer.yml", "--branch", branch, "--event",
            "pull_request", "--limit", "20", "--json"]  # fmt: skip
    args.append("databaseId,headSha,conclusion,createdAt")
    runs = json.loads(run(args, capture_output=True, text=True, check=True).stdout)
    until = datetime.fromisoformat(failed) if failed else None
    ok = [
        r["headSha"]
        for r in runs
        if r["databaseId"] != run_id
        and r["conclusion"] == "success"
        and (until is None or datetime.fromisoformat(r["createdAt"]) <= until)
    ]
    return ok[0] if ok else ""


def main(argv: Sequence[str] | None = None, run: Run = subprocess.run) -> int:
    branch, run_id, head, number = argv if argv is not None else sys.argv[1:]
    asked = failed(comments(run, int(number)))
    reviewed = previous(run, branch, int(run_id), asked)
    mode = scope(reviewed, head, bool(asked))
    print(f"previous={reviewed}\nmode={mode}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
