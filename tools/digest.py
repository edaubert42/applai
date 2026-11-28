"""Comment on the pinned « Auto-merge digest » issue the PRs github-actions merged (ADR 0010).

Run each day by .github/workflows/agent-digest.yml. It finds the open issue titled TITLE, or
creates and pins it; pins it again if it is not. It lists the PRs github-actions merged after
the window its last comment closed (every one when it has none) and up to the run's start, then
comments them with their titles and links and that new end; with none, it comments nothing.
A PR merging while it runs falls in the next window. When a `gh` call fails, the job summary
says why and nothing is posted: the next run lists the same PRs.

Usage: python3 tools/digest.py
"""

import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from lesson import Run, _quiet, by_login, gh_json, gh_list

TITLE = "Auto-merge digest"
BOT = "github-actions[bot]"
LIMIT = 1000  # merged PRs read, newest created first: auto-merge merges recent ones
_UNTIL = re.compile(r"<!-- digest-until: (\S+) -->")
BODY = (
    "Each day, `tools/digest.py` comments here the PRs github-actions merged (ADR 0010)."
    " Read them to be able to explain the code."
)


def _gh(run: Run, *args: str) -> str:
    done = run(["gh", *args], capture_output=True, text=True)
    done.check_returncode()
    return done.stdout


def digest_issue(run: Run) -> int:
    """The open digest issue, created then pinned when missing, pinned again when not."""
    fields = "number,title,isPinned"
    issues = gh_json(
        run, "issue", "list", "--state", "open", "--limit", str(LIMIT), "--json", fields
    )
    found = next((issue for issue in issues if issue["title"] == TITLE), None)
    if found is None:
        url = _gh(run, "issue", "create", "--title", TITLE, "--body", BODY).strip()
        found = {"number": int(url.rsplit("/", 1)[-1]), "isPinned": False}
    if not found["isPinned"]:
        _gh(run, "issue", "pin", str(found["number"]))
    return found["number"]


def _merged_by_actions(pr: dict[str, Any]) -> bool:
    merger: dict[str, Any] = pr.get("mergedBy") or {}
    login = str(merger.get("login") or "")
    return login.removeprefix("app/").removesuffix("[bot]") == "github-actions"


def _at(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def merged_since(run: Run, since: str | None, until: datetime) -> list[dict[str, Any]]:
    """The PRs github-actions merged after `since` (None: ever) and up to `until`, oldest first."""
    fields = "number,title,url,mergedAt,mergedBy"
    prs = gh_json(run, "pr", "list", "--state", "merged", "--limit", str(LIMIT), "--json", fields)
    start = _at(since) if since else None
    listed = [
        pr
        for pr in prs
        if _merged_by_actions(pr)
        and (start is None or _at(pr["mergedAt"]) > start)
        and _at(pr["mergedAt"]) <= until
    ]
    return sorted(listed, key=lambda pr: _at(pr["mergedAt"]))


def main(
    run: Run = subprocess.run,
    env: Mapping[str, str] = os.environ,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    def report(line: str) -> None:
        print(line)
        if summary := env.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a", encoding="utf-8") as file:
                file.write(line + "\n")

    until = now().replace(microsecond=0)
    stamp = until.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        number = digest_issue(run)
        comments = gh_list(run, f"issues/{number}/comments")
        ends = [_UNTIL.search(c["body"] or "") for c in comments if by_login(c, BOT)]
        since = next((end.group(1) for end in reversed(ends) if end), None)
        prs = merged_since(run, since, until)
        if not prs:
            report(f"No PR merged itself since {since or 'the start'}: #{number} unchanged.")
            return 0
        lines = [f"- [#{pr['number']}]({pr['url']}) {_quiet(pr['title'])}" for pr in prs]
        head = f"PRs github-actions merged since {since or 'the start'}, up to {stamp}:"
        body = "\n".join([head, "", *lines, "", f"<!-- digest-until: {stamp} -->"])
        _gh(run, "issue", "comment", str(number), "--body", body)
    except subprocess.CalledProcessError as error:
        report(f"Digest not posted: gh failed ({' '.join(error.cmd)}): {error.stderr}".strip())
        return 1
    except ValueError as error:  # gh printed something that is not JSON or an issue URL
        report(f"Digest not posted: unreadable gh output ({error}).")
        return 1
    report(f"Listed {len(prs)} PRs on #{number}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
