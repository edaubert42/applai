"""Say what the reviewer reads: the whole PR, only what changed since its last review, or nothing.

`full`: no earlier review, or its commit is unknown. `skip`: no commit since (a run on a head
already reviewed, after a description edit), or the latest verdict is `changes needed` and every
commit since, merges and main's own commits left out, starts with `Fix CI:`: such commits cannot
have fixed the findings, so they get no second failed review (ADR 0017). The next push that is not
a CI repair is read as a delta that includes them. `delta`: anything else, `Fix CI:` repairs and
merges of main after a `ready to merge` included, so such a head gets a verdict (ADR 0015).

The earlier review is the head of the latest successful reviewer run on the branch started before
the latest verdict, this run excepted: a failed run posted no verdict (tools/review_verdict.py),
so it reviewed nothing (#835), and a successful run started since skipped its head. Verdicts are
read on the branch's PR; when they cannot be read, the run fails: it never skips a review.

Usage: python tools/review_scope.py BRANCH RUN_ID HEAD   (prints previous= and mode= lines)
"""

import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from lesson import REVIEWER, by_login
from questions import comments

Run = Callable[..., subprocess.CompletedProcess[str]]

VERDICT = "Verdict:"
CHANGES = "Verdict: changes needed"
CI_REPAIR = "Fix CI:"  # the fixer's own repair commits
MAIN = "origin/main"


def _body(comment: dict[str, Any]) -> str:
    return str(comment.get("body") or "")


def _ci_repairs_only(previous: str, head: str) -> bool:
    """True when every commit since `previous`, merges and main's own left out, is a CI repair."""
    log = ["git", "log", "--no-merges", "--format=%s", f"^{MAIN}", f"{previous}..{head}"]
    done = subprocess.run(log, capture_output=True, text=True)
    if done.returncode != 0:  # main is not fetched: the commits are read as any push
        return False
    return all(subject.startswith(CI_REPAIR) for subject in done.stdout.splitlines())


def scope(previous: str, head: str, changes_needed: bool = False) -> str:
    if not previous:
        return "full"
    log = subprocess.run(["git", "rev-list", f"{previous}..{head}"], capture_output=True, text=True)
    if log.returncode != 0:  # the reviewed commit is not in this history
        return "full"
    if not log.stdout.strip():
        return "skip"
    return "skip" if changes_needed and _ci_repairs_only(previous, head) else "delta"


def previous(run: Run, branch: str, run_id: int, verdict: dict[str, Any] | None) -> str:
    """The head of the latest successful reviewer run started before `verdict`, else ''."""
    if verdict is None:
        return ""
    posted = datetime.fromisoformat(str(verdict["created_at"]))
    args = ["gh", "run", "list", "--workflow", "agent-reviewer.yml", "--branch", branch, "--event",
            "pull_request", "--limit", "20", "--json",
            "databaseId,headSha,conclusion,createdAt"]  # fmt: skip
    runs = json.loads(run(args, capture_output=True, text=True, check=True).stdout)
    ok = [
        r["headSha"]
        for r in runs
        if r["databaseId"] != run_id
        and r["conclusion"] == "success"
        and datetime.fromisoformat(r["createdAt"]) <= posted
    ]
    return ok[0] if ok else ""


def main(argv: Sequence[str] | None = None, run: Run = subprocess.run) -> int:
    branch, run_id, head = argv if argv is not None else sys.argv[1:]
    try:
        pr = run(["gh", "pr", "view", branch, "--json", "number", "--jq", ".number"],
                 capture_output=True, text=True)  # fmt: skip
        pr.check_returncode()
        thread = comments(run, int(pr.stdout))
    except subprocess.CalledProcessError as error:
        print(f"the reviewer's verdicts: gh failed ({error.returncode})", file=sys.stderr)
        return 1
    verdicts = [c for c in thread if by_login(c, REVIEWER) and _body(c).startswith(VERDICT)]
    latest = verdicts[-1] if verdicts else None
    reviewed = previous(run, branch, int(run_id), latest)
    changes = latest is not None and _body(latest).startswith(CHANGES)
    print(f"previous={reviewed}\nmode={scope(reviewed, head, changes)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
