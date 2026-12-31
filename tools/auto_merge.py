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
owner, unless it only lowers tools/structure_baseline.txt (ADR 0021), or changes a screenshot tool
or an ADR about the product (ADR 0029). While the latest run of CI or
Frontend on main is red, only the PR that closes the red-main issue merges (ADR 0022); `--branch
main`, run when one turns green there, tries every open PR, as no check of theirs completes again.

Usage: python3 tools/auto_merge.py PR | --branch BRANCH
"""

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from lesson import REVIEWER, Run, by_login, gh_json, gh_list
from red_main import LABEL as RED_MAIN
from structure import BASELINE

PROTECTED = (".github/", "tools/", "docs/adr/")  # the gates, this job, the rules; and CLAUDE.md
# Under PROTECTED, what merges itself all the same (ADR 0029): the tools that only draw a PR's
# images, and a change to an ADR about the product that speaks of nothing the owner decides:
# sending, autonomy, facts, private data, the agents that build applAI. A new ADR waits.
DRAWING = {
    *("tools/screenshot.py", "tools/panel_screen.py"),
    *("tools/demo_gif.py", "tools/ui_labels.json"),
}
PRODUCT_ADRS = {"0005", "0006", "0007", "0018", "0019", "0020"}
OWNERS_WORDS = re.compile(
    r"\b(send(s|ing)?|sent|submi\w+|(un)?lock\w*|gates?|autonom\w+|facts?|private|merg\w+"
    r"|coder|reviewer|fixer|answerer|learner|workflows?)\b",
    re.IGNORECASE,
)
VERDICT = "Verdict: "
READY = "Verdict: ready to merge"
MAIN_CHECKS = ("ci.yml", "frontend-ci.yml")
CLOSED_LABELS = """query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) { pullRequest(number: $number) {
    closingIssuesReferences(first: 20) { nodes { labels(first: 20) { nodes { name } } } } } }
}"""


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


def waits(path: str, file: dict[str, Any]) -> bool:
    """Whether the PR's change to this file, or to its former name, is the owner's to merge."""
    if adr := re.fullmatch(r"docs/adr/(\d{4})-[^/]+\.md", path):
        patch = file.get("patch") or ""  # GitHub gives none when it is too long
        changed = [line for line in patch.split("\n") if line.startswith(("-", "+"))]
        product = adr[1] in PRODUCT_ADRS and file.get("status") == "modified" and changed
        return not product or any(map(OWNERS_WORDS.search, changed))
    return path not in DRAWING and (
        path.startswith(PROTECTED) or path.split("/")[-1] == "CLAUDE.md"
    )


def refusal(run: Run, number: int, pr: dict[str, Any]) -> str | None:
    """Why the PR must not merge itself, or None: an open PR of this repository that changes no
    file that waits for the owner (renamed from one included), but to lower BASELINE."""
    if pr["state"] != "OPEN":
        return "not open"
    if pr["isCrossRepository"]:
        return "from a fork"
    if pr["mergeable"] == "CONFLICTING":
        return "in conflict with main"
    for file in gh_list(run, f"pulls/{number}/files"):
        if lowers_baseline(file):
            continue
        for path in (file["filename"], file.get("previous_filename")):
            if path and waits(path, file):
                return f"changes {path}"
    return None


def _gh(run: Run, *args: str, **options: Any) -> subprocess.CompletedProcess[str]:
    return run(["gh", *args], capture_output=True, text=True, **options)


def red_run(run: Run) -> str | None:
    """The URL of the latest completed run of CI or Frontend on main when it is red, else None.
    A cancelled run says nothing of main."""
    for workflow in MAIN_CHECKS:
        on_main = ("--branch", "main", "--event", "push", "--status", "completed")
        fields = ("--limit", "10", "--json", "conclusion,url")
        runs = gh_json(run, "run", "list", "--workflow", workflow, *on_main, *fields)
        latest = next((r for r in runs if r["conclusion"] != "cancelled"), None)
        if latest and latest["conclusion"] != "success":
            return str(latest["url"])
    return None


def repairs_main(run: Run, number: int) -> bool:
    """Whether the PR closes the issue tools/red_main.py opened."""
    names = ("-F", "owner={owner}", "-F", "repo={repo}", "-F", f"number={number}")
    found = gh_json(run, "api", "graphql", *names, "-f", f"query={CLOSED_LABELS}")
    issues = found["data"]["repository"]["pullRequest"]["closingIssuesReferences"]["nodes"]
    return any(label["name"] == RED_MAIN for i in issues for label in i["labels"]["nodes"])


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
    if (red := red_run(run)) and not repairs_main(run, number):
        return f"main is red: {red}"
    return None


def merge(run: Run, number: int, env: Mapping[str, str], report: Callable[[str], None]) -> int:
    """Merge one PR when every rule holds; else report why. 1 when gh failed."""
    name = f"#{number}"
    fields = "state,headRefName,headRefOid,isCrossRepository,mergeable"
    view = ("pr", "view", str(number), "--json", fields)
    try:
        pr = gh_json(run, *view)
        if reason := refusal(run, number, pr):
            report(f"Not merged {name}: {reason}.")
            return 0
        if reason := blocked(run, number, pr):
            report(f"Not merged {name} yet: {reason}.")
            return 0
        command = ("pr", "merge", str(number), "--squash", "--admin", "--match-head-commit")
        merged = _gh(run, *command, pr["headRefOid"], env={**env, "GH_TOKEN": env["MERGE_TOKEN"]})
        if merged.returncode == 0:
            report(f"Merged {name} at {pr['headRefOid']}.")
            return 0
        # Merged by another run meanwhile, or a conflict GitHub had not computed yet.
        if reason := refusal(run, number, gh_json(run, *view)):
            report(f"Not merged {name}: {reason}.")
            return 0
    except subprocess.CalledProcessError as error:
        report(f"Not merged {name}: gh failed ({' '.join(error.cmd)}): {error.stderr}".strip())
        return 1
    body = f"Auto-merge failed: {merged.stderr.strip()}. The next completed check tries again."
    report(body)
    if _gh(run, "pr", "comment", str(number), "--body", body).returncode != 0:
        report(f"The comment on {name} failed too.")
    return 1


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
    if not env.get("MERGE_TOKEN"):
        report(f"Not merged {name}: MERGE_TOKEN is not set in the `merge` environment.")
        return 0
    if args.pr:
        return merge(run, args.pr, env, report)
    head = () if args.branch == "main" else ("--head", args.branch)
    limit = ("--limit", "100") if args.branch == "main" else ()
    try:
        fields = ("--state", "open", *limit, "--json", "number,isCrossRepository")
        listed = gh_json(run, "pr", "list", *head, *fields)
    except subprocess.CalledProcessError as error:
        report(f"Not merged {name}: gh failed ({' '.join(error.cmd)}): {error.stderr}".strip())
        return 1
    ours = [p["number"] for p in listed if not p["isCrossRepository"]]
    if not ours:
        report(f"Nothing to merge: no open PR of this repository on {args.branch}.")
    return max((merge(run, number, env, report) for number in ours), default=0)


if __name__ == "__main__":
    sys.exit(main())
