"""digest.py: a pinned issue lists each day the PRs that merged themselves (issue #318, ADR 0010).

GitHub is faked through `gh` (the network).
"""

import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from digest import TITLE, main

BOT = "github-actions[bot]"
URL = "https://github.com/example/applai"
NOW = datetime(2026, 11, 3, 7, 0, tzinfo=UTC)
LAST = "2026-11-02T07:00:00Z"  # the window the digest's last comment closed


def _pr(number: int, merged_at: str, login: str = "app/github-actions") -> dict[str, Any]:
    title = f"Offers: change {number} of a fictional agent"
    merged_by = {"login": login, "is_bot": login.startswith("app/")}
    return {"number": number, "title": title, "url": f"{URL}/pull/{number}"} | {
        "mergedAt": merged_at,
        "mergedBy": merged_by,
    }


def _comment(body: str, login: str = BOT) -> dict[str, Any]:
    return {"user": {"login": login}, "body": body, "created_at": "2026-11-02T07:00:05Z"}


class FakeGh:
    """Stands in for GitHub: serves issues, comments and merged PRs, records what it writes."""

    def __init__(self, issues: list[dict[str, Any]], prs: list[dict[str, Any]]) -> None:
        self.issues = issues
        self.comments: dict[int, list[dict[str, Any]]] = {i["number"]: [] for i in issues}
        self.prs = prs
        self.fail: dict[str, str] = {}
        self.calls: list[list[str]] = []

    def written(self, *command: str) -> list[list[str]]:
        return [call for call in self.calls if call[1 : 1 + len(command)] == list(command)]

    def __call__(self, args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        if stderr := self.fail.get(" ".join(args[1:3])):
            return subprocess.CompletedProcess(args, 1, "", stderr)
        match args:
            case ["gh", "issue", "list", "--state", "open", *_]:
                return _ok(args, json.dumps(self.issues))
            case ["gh", "issue", "create", "--title", title, "--body", _]:
                number = 40 + len(self.issues)
                self.issues.append({"number": number, "title": title, "isPinned": False})
                self.comments[number] = []
                return _ok(args, f"{URL}/issues/{number}\n")
            case ["gh", "issue", "pin", number]:
                [issue] = [i for i in self.issues if str(i["number"]) == number]
                issue["isPinned"] = True
                return _ok(args)
            case ["gh", "api", "--paginate", "--slurp", path]:
                found = re.fullmatch(r"repos/\{owner\}/\{repo\}/issues/(\d+)/comments\?.*", path)
                assert found, path
                return _ok(args, json.dumps([self.comments[int(found.group(1))]]))
            case ["gh", "pr", "list", "--state", "merged", *_]:
                return _ok(args, json.dumps(self.prs))
            case ["gh", "issue", "comment", number, "--body", body]:
                self.comments[int(number)].append(_comment(body))
                return _ok(args)
            case _:
                raise AssertionError(f"unexpected gh call: {args}")


def _ok(args: list[str], stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")


def _digest(number: int = 9, comments: list[dict[str, Any]] | None = None) -> FakeGh:
    gh = FakeGh([{"number": number, "title": TITLE, "isPinned": True}], [])
    gh.comments[number] = comments or []
    return gh


def _last() -> dict[str, Any]:
    return _comment(f"- #1 earlier\n<!-- digest-until: {LAST} -->")


@pytest.fixture
def summary(tmp_path: Path) -> Path:
    return tmp_path / "summary.md"


def _run(gh: FakeGh, summary: Path, now: datetime = NOW) -> int:
    return main(run=gh, env={"GITHUB_STEP_SUMMARY": str(summary)}, now=lambda: now)


def test_with_no_digest_issue_the_run_creates_and_pins_it_once(summary: Path):
    # An issue whose title only starts alike is not the digest.
    gh = FakeGh([{"number": 3, "title": f"{TITLE} draft", "isPinned": False}], [])
    assert _run(gh, summary) == 0
    assert _run(gh, summary) == 0
    [create] = gh.written("issue", "create")
    assert create[4] == TITLE
    assert gh.written("issue", "pin") == [["gh", "issue", "pin", "41"]]
    assert gh.written("issue", "comment") == []  # nothing merged itself


def test_a_run_lists_only_what_github_actions_merged_since_the_last_comment(summary: Path):
    gh = _digest(comments=[_last(), _comment("Read, thanks.", login="owner-fictional")])
    gh.prs = [
        _pr(14, "2026-11-02T12:00:00Z"),
        _pr(15, "2026-11-02T13:00:00Z", login="owner-fictional"),  # merged by hand
        _pr(13, "2026-11-01T12:00:00Z"),  # listed by the last comment
        _pr(16, "2026-11-03T06:00:00Z", login="github-actions[bot]"),
    ]
    assert _run(gh, summary) == 0
    [comment] = gh.written("issue", "comment")
    assert comment[3] == "9"
    body = comment[-1]
    assert f"[#14]({URL}/pull/14) Offers: change 14 of a fictional agent" in body
    assert f"[#16]({URL}/pull/16)" in body
    assert "#15" not in body and "#13" not in body


def test_a_pr_merging_during_the_run_is_listed_by_the_next_one(summary: Path):
    gh = _digest(comments=[_last()])
    gh.prs = [_pr(14, "2026-11-03T07:00:01Z")]  # after the run began reading
    assert _run(gh, summary) == 0
    assert gh.written("issue", "comment") == []
    assert _run(gh, summary, now=datetime(2026, 11, 4, 7, 0, tzinfo=UTC)) == 0
    [comment] = gh.written("issue", "comment")
    assert "[#14]" in comment[-1]


def test_a_run_with_no_new_merge_posts_nothing(summary: Path):
    gh = _digest(comments=[_last()])
    gh.prs = [_pr(13, "2026-11-01T12:00:00Z"), _pr(15, "2026-11-02T13:00:00Z", "owner-x")]
    assert _run(gh, summary) == 0
    assert gh.written("issue", "comment") == []
    assert "No PR merged itself" in summary.read_text()


# Each `gh` call of a run, and whether the digest exists before it.
CALLS = {"issue list": False, "issue create": False, "issue pin": False, "api --paginate": True}


@pytest.mark.parametrize("call", [*CALLS, "pr list"])
def test_a_failing_gh_call_posts_nothing_and_the_next_run_lists_the_same_prs(
    summary: Path, call: str
):
    gh = _digest() if CALLS.get(call, True) else FakeGh([], [])
    gh.prs = [_pr(14, "2026-11-02T12:00:00Z")]
    gh.fail[call] = "HTTP 502"
    assert _run(gh, summary) == 1
    assert gh.written("issue", "comment") == []
    assert "HTTP 502" in summary.read_text()
    gh.fail = {}
    assert _run(gh, summary) == 0
    [comment] = gh.written("issue", "comment")
    assert "[#14]" in comment[-1]
    assert len([i for i in gh.issues if i["title"] == TITLE]) == 1
    assert all(i["isPinned"] for i in gh.issues if i["title"] == TITLE)


def test_a_failing_comment_is_reported_and_the_next_run_posts_the_same_prs(summary: Path):
    gh = _digest(comments=[_last()])
    gh.prs = [_pr(14, "2026-11-02T12:00:00Z")]
    gh.fail["issue comment"] = "HTTP 502"
    assert _run(gh, summary) == 1
    assert gh.comments[9] == [_last()]
    assert "HTTP 502" in summary.read_text()
    gh.fail = {}
    assert _run(gh, summary, now=datetime(2026, 11, 4, 7, 0, tzinfo=UTC)) == 0
    assert "[#14]" in gh.comments[9][-1]["body"]


def test_a_mention_in_a_title_is_put_in_code_so_that_it_notifies_nobody(summary: Path):
    gh = _digest(comments=[_last()])
    gh.prs = [_pr(14, "2026-11-02T12:00:00Z") | {"title": "Fix what @owner-fictional found"}]
    assert _run(gh, summary) == 0
    [comment] = gh.written("issue", "comment")
    assert "Fix what `@owner-fictional` found" in comment[-1]


def test_gh_output_that_does_not_parse_is_reported_and_nothing_is_posted(summary: Path):
    gh = _digest(comments=[_last()])
    gh.prs = [_pr(14, "2026-11-02T12:00:00Z")]

    def garbled(args: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if args[1:3] == ["pr", "list"]:
            return _ok(args, "<html>bad gateway</html>")
        return gh(args, **kw)

    assert main(run=garbled, env={"GITHUB_STEP_SUMMARY": str(summary)}, now=lambda: NOW) == 1
    assert gh.written("issue", "comment") == []
    assert "unreadable gh output" in summary.read_text()
    assert _run(gh, summary) == 0
    assert "[#14]" in gh.comments[9][-1]["body"]
