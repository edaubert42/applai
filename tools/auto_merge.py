"""Merge a PR whose latest reviewer verdict is ready to merge on its head (ADR 0010, 0015).

Run by .github/workflows/agent-merge.yml on each completed check of a PR (#835). Unless AUTO_MERGE
is `on`, MERGE_TOKEN is set and `refusal` finds nothing, it writes why to the job summary only.
Each run checks once, so the last check to finish merges: it waits for none, and
merges only when all are green and the latest verdict is `ready to merge`, posted by a reviewer
run on the head it merges. `--match-head-commit` refuses a push that lands meanwhile. Only the
merge uses MERGE_TOKEN, the owner's token: it passes the ruleset's code owner review, and as a
merge by a person it starts agent-unblock and agent-learner like the owner's own merges.
Blocked, it says why in the job summary only; a failing merge posts one PR comment.
A PR merged by another run is `not open`. A PR that changes the gates or the rules waits for the
owner, unless it only lowers tools/structure_baseline.txt (ADR 0021).

Usage: python3 tools/auto_merge.py PR | --branch BRANCH
"""

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from lesson import REVIEWER, Run, by_login, gh_json, gh_list
from structure import BASELINE

PROTECTED = (".github/", "tools/", "docs/adr/")  # the gates, this job, the rules; and CLAUDE.md
VERDICT = "Verdict: "
READY = "Verdict: ready to merge"


def lowers_baseline(file: dict[str, Any]) -> bool:
    """Whether a file of the PR is BASELINE, changed only by numbers lowered or lines removed
    (ADR 0021). Anything its patch does not prove is False."""
    if file["filename"] != BASELINE or file.get("status") != "modified" or not file.get("patch"):
        return False
    # Not splitlines(): it would hide what follows a form feed, a new line for structure.py.
    changed = [line for line in file["patch"].split("\n") if line.startswith(("-", "+"))]
    numbers: dict[str, dict[str, int]] = {"-": {}, "+": {}}
    for line in changed:
        entry = re.fullmatch(r"(\S+) ([0-9]+)", line[1:])
        if not entry or entry[1] in numbers[line[0]]:
            return False
        numbers[line[0]][entry[1]] = int(entry[2])
    old, new = numbers["-"], numbers["+"]
    return all(path in old and number < old[path] for path, number in new.items())


def refusal(run: Run, number: int, pr: dict[str, Any]) -> str | None:
    """Why the PR must not merge itself, or None: an open PR of this repository that changes no
    file under PROTECTED nor a CLAUDE.md (renamed from one included), but to lower BASELINE."""
    if pr["state"] != "OPEN":
        return "not open"
    if pr["isCrossRepository"]:
        return "from a fork"
    for file in gh_list(run, f"pulls/{number}/files"):
        if lowers_baseline(file):
            continue
        for path in (file["filename"], file.get("previous_filename")):
            if path and (path.startswith(PROTECTED) or path.split("/")[-1] == "CLAUDE.md"):
                return f"changes {path}"
    return None


def _gh(run: Run, *args: str, **options: Any) -> subprocess.CompletedProcess[str]:
    return run(["gh", *args], capture_output=True, text=True, **options)


def blocked(run: Run, number: int, pr: dict[str, Any]) -> str | None:
    """Why the head must not merge now, or None."""
    checks = _gh(run, "pr", "checks", str(number))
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
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("pr", type=int, nargs="?")
    target.add_argument("--branch", help="the branch of a completed check: its open PR")
    args = parser.parse_args(argv)
    name = f"#{args.pr}" if args.pr else args.branch

    def report(line: str) -> None:
        print(line)
        if summary := env.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a", encoding="utf-8") as file:
                file.write(line + "\n")

    if env.get("AUTO_MERGE") != "on":
        report(f"Not merged {name}: AUTO_MERGE is not on.")
        return 0
    if not (token := env.get("MERGE_TOKEN")):
        report(f"Not merged {name}: MERGE_TOKEN is not set in the `merge` environment.")
        return 0
    view = ("pr", "view", "--json", "state,headRefName,headRefOid,isCrossRepository")
    try:
        if args.branch:
            fields = ("--state", "open", "--json", "number,isCrossRepository")
            listed = gh_json(run, "pr", "list", "--head", args.branch, *fields)
            ours = [p["number"] for p in listed if not p["isCrossRepository"]]
            if not ours:
                report(f"Nothing to merge: no open PR of this repository on {args.branch}.")
                return 0
            args.pr, name = ours[0], f"#{ours[0]}"
        number = str(args.pr)
        pr = gh_json(run, *view[:2], number, *view[2:])
        if reason := refusal(run, args.pr, pr):
            report(f"Not merged {name}: {reason}.")
            return 0
        if reason := blocked(run, args.pr, pr):
            report(f"Not merged {name} yet: {reason}.")
            return 0
        merge = ("pr", "merge", number, "--squash", "--admin", "--match-head-commit")
        merged = _gh(run, *merge, pr["headRefOid"], env={**env, "GH_TOKEN": token})
        if merged.returncode == 0:
            report(f"Merged {name} at {pr['headRefOid']}.")
            return 0
        if gh_json(run, *view[:2], number, *view[2:])["state"] != "OPEN":
            report(f"Not merged {name}: not open (another run merged or closed it).")
            return 0
    except subprocess.CalledProcessError as error:
        report(f"Not merged {name}: gh failed ({' '.join(error.cmd)}): {error.stderr}".strip())
        return 1
    body = f"Auto-merge failed: {merged.stderr.strip()}. The next completed check tries again."
    report(body)
    if _gh(run, "pr", "comment", number, "--body", body).returncode != 0:
        report(f"The comment on {name} failed too.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
