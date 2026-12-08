"""Merge a PR whose latest reviewer verdict is ready to merge on its head (ADR 0010, 0015).

Run by .github/workflows/agent-merge.yml on a `Verdict: ready to merge` comment. Unless AUTO_MERGE
is `on`, MERGE_TOKEN is set and `refusal` finds nothing, it writes why to the job summary only.
Then it waits up to 30 minutes for every check of the PR (the reviewer's run among them) and
merges only when all are green and the latest verdict is `ready to merge`, posted by a reviewer
run on the head it merges. `--match-head-commit` refuses a push that lands meanwhile. Only the
merge uses MERGE_TOKEN, the owner's token: it passes the ruleset's code owner review, and as a
merge by a person it starts agent-unblock and agent-learner like the owner's own merges.
When the merge is blocked, one PR comment says why. A run started again after a merge refuses it.

Usage: python3 tools/auto_merge.py PR
"""

import argparse
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from lesson import REVIEWER, Run, by_login, gh_json, gh_list

PROTECTED = (".github/", "tools/", "docs/adr/")  # the gates, this job, the rules; and CLAUDE.md
WAIT = 30 * 60  # seconds the PR's checks may take
VERDICT = "Verdict: "
READY = "Verdict: ready to merge"


def refusal(run: Run, number: int, pr: dict[str, Any]) -> str | None:
    """Why the PR must not merge itself, or None: an open PR of this repository that changes no
    file under PROTECTED nor a CLAUDE.md (renamed from one included)."""
    if pr["state"] != "OPEN":
        return "not open"
    if pr["isCrossRepository"]:
        return "from a fork"
    for file in gh_list(run, f"pulls/{number}/files"):
        for path in (file["filename"], file.get("previous_filename")):
            if path and (path.startswith(PROTECTED) or path.split("/")[-1] == "CLAUDE.md"):
                return f"changes {path}"
    return None


def _gh(run: Run, *args: str, **options: Any) -> subprocess.CompletedProcess[str]:
    return run(["gh", *args], capture_output=True, text=True, **options)


def blocked(run: Run, number: int, pr: dict[str, Any]) -> str | None:
    """Wait for the checks, then why the head must not merge, or None."""
    try:
        checks = _gh(run, "pr", "checks", str(number), "--watch", "--interval", "30", timeout=WAIT)
    except subprocess.TimeoutExpired:
        return f"the checks did not finish within {WAIT // 60} minutes"
    if checks.returncode != 0:
        return f"a check is red, pending or cancelled, or gh failed: {checks.stderr.strip()}"
    # Every agent comments as the reviewer's login: a reviewer run on the head must post it.
    verdicts = [
        c
        for c in gh_list(run, f"issues/{number}/comments")
        if by_login(c, REVIEWER) and (c["body"] or "").startswith(VERDICT)
    ]
    if not verdicts:
        return "no reviewer verdict"
    latest = max(verdicts, key=lambda c: c["created_at"])
    if not latest["body"].startswith(READY):
        return "the latest verdict is not ready to merge"
    fields = ["--limit", "50", "--json", "headSha,startedAt,updatedAt"]
    runs = gh_json(
        run,
        "run",
        "list",
        "--workflow",
        "agent-reviewer.yml",
        "--branch",
        pr["headRefName"],
        *fields,
    )
    posted = latest["created_at"]
    if not any(
        r["headSha"] == pr["headRefOid"] and r["startedAt"] <= posted <= r["updatedAt"]
        for r in runs
    ):
        return "the latest verdict was not posted on the head"
    return None


def main(
    argv: Sequence[str] | None = None,
    run: Run = subprocess.run,
    env: Mapping[str, str] = os.environ,
) -> int:
    parser = argparse.ArgumentParser(description="Merge a PR found ready on its head.")
    parser.add_argument("pr", type=int)
    args = parser.parse_args(argv)

    def report(line: str) -> None:
        print(line)
        if summary := env.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a", encoding="utf-8") as file:
                file.write(line + "\n")

    if env.get("AUTO_MERGE") != "on":
        report(f"Not merged #{args.pr}: AUTO_MERGE is not on.")
        return 0
    if not (token := env.get("MERGE_TOKEN")):
        report(f"Not merged #{args.pr}: MERGE_TOKEN is not set in the `merge` environment.")
        return 0
    try:
        pr = gh_json(
            run,
            "pr",
            "view",
            str(args.pr),
            "--json",
            "state,headRefName,headRefOid,isCrossRepository",
        )
        if reason := refusal(run, args.pr, pr):
            report(f"Not merged #{args.pr}: {reason}.")
            return 0
        failure = blocked(run, args.pr, pr)
    except subprocess.CalledProcessError as error:
        report(f"Not merged #{args.pr}: gh failed ({' '.join(error.cmd)}): {error.stderr}".strip())
        return 1
    if failure is None:
        merge = ("pr", "merge", str(args.pr), "--squash", "--admin", "--match-head-commit")
        merged = _gh(run, *merge, pr["headRefOid"], env={**env, "GH_TOKEN": token})
        if merged.returncode == 0:
            report(f"Merged #{args.pr} at {pr['headRefOid']}.")
            return 0
        failure = f"the merge failed: {merged.stderr.strip()}"
    body = f"Auto-merge stopped: {failure}. The PR stays open for the owner."
    report(body)
    if _gh(run, "pr", "comment", str(args.pr), "--body", body).returncode != 0:
        report(f"The comment on #{args.pr} failed too.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
