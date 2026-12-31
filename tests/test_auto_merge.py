"""auto_merge.py: a PR whose latest verdict is ready on its head merges itself (ADR 0010, 0015).

It runs each time a check of the PR completes (#835): the last one to finish merges it; and when
a run turns green on main, for the PRs a red main held back (ADR 0022).
GitHub is faked through `gh` (the network); the workflows are read at the paths GitHub runs.
"""

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from auto_merge import main

ROOT = Path(__file__).parents[1]
WORKFLOWS = ROOT / ".github/workflows"
REPO = "example/applai"
REVIEWER = "claude[bot]"
HEAD = "4f1c2b0a9d"
OLD = "0a9d4f1c2b"
TOKEN = "merge-token-of-the-fictional-owner"


def _verdict(body: str, at: str) -> dict[str, Any]:
    return {"user": {"login": REVIEWER}, "body": body, "created_at": at}


def _run(sha: str, start: str, end: str) -> dict[str, Any]:
    return {"headSha": sha, "startedAt": start, "updatedAt": end}


CHANGES = _verdict("Verdict: changes needed\n- Tests: no failing case.", "2026-11-02T09:05:00Z")
READY = _verdict("Verdict: ready to merge", "2026-11-02T10:05:00Z")
OWNER_READY = READY | {"user": {"login": "owner-of-the-fork"}}
# Reviewer runs, newest first: one on the old head, one on HEAD.
ON_OLD = _run(OLD, "2026-11-02T09:00:00Z", "2026-11-02T09:06:00Z")
ON_HEAD = _run(HEAD, "2026-11-02T10:00:00Z", "2026-11-02T10:06:00Z")
BRANCH = "feature/offer-url"
LISTED = {"number": 12, "isCrossRepository": False}
PROTECTED = (".github/a.yml", "tools/a.py", "docs/adr/a.md", "CLAUDE.md", "src/CLAUDE.md")
BASELINE = "tools/structure_baseline.txt"


class FakeGh:
    """Stands in for GitHub: serves PR 12, records what it writes and with which token."""

    def __init__(self, **changes: Any) -> None:
        self.pr: dict[str, Any] = {"state": "OPEN", "headRefName": BRANCH, "mergeable": "MERGEABLE"}
        self.pr |= {"headRefOid": HEAD, "isCrossRepository": False} | changes.pop("pr", {})
        self.comments = changes.pop("comments", [CHANGES, READY])
        self.runs = changes.pop("runs", [ON_HEAD, ON_OLD])
        self.files = changes.pop("files", [{"filename": "src/applai/offers.py"}])
        self.checks: int = changes.pop("checks", 0)  # gh pr checks: 8 pending, 1 red
        self.fail: dict[str, str] = changes.pop("fail", {})
        self.listed: list[dict[str, Any]] = changes.pop("listed", [LISTED])  # by its branch
        self.race = changes.pop("race", False)  # another run merges it just before this one
        self.conflict = changes.pop("conflict", False)  # known only once the merge is tried
        # The completed runs of each workflow on main, newest first; the labels of what 12 closes.
        self.main = {"ci.yml": ["success"], "frontend-ci.yml": ["success"]}
        self.main |= changes.pop("main", {})
        self.closes: list[str] = changes.pop("closes", ["ready-for-agent"])
        assert not changes, changes
        self.calls: list[list[str]] = []
        self.merge_tokens: list[str] = []

    def written(self, *command: str) -> list[list[str]]:
        return [call for call in self.calls if call[1 : 1 + len(command)] == list(command)]

    def __call__(self, args: list[str], **options: Any):
        self.calls.append(args)
        if stderr := self.fail.get(" ".join(args[1:3])):
            return subprocess.CompletedProcess(args, 1, "", stderr)
        match args:
            case ["gh", "pr", "view", "12", "--json", _]:
                return _ok(args, json.dumps(self.pr))
            case ["gh", "api", "--paginate", "--slurp", path]:
                found = re.search(r"/(issues|pulls)/12/(comments|files)\?", path)
                assert found, path
                return _ok(args, json.dumps([getattr(self, found.group(2))]))
            case ["gh", "run", "list", "--workflow", "agent-reviewer.yml", "--branch", branch, *_]:
                assert branch == self.pr["headRefName"]
                return _ok(args, json.dumps(self.runs))
            case ["gh", "run", "list", "--workflow", workflow, "--branch", "main", *rest]:
                assert " ".join(rest[:4]) == "--event push --status completed"
                url = f"https://github.example.org/runs/{workflow}"
                return _ok(
                    args, json.dumps([{"conclusion": c, "url": url} for c in self.main[workflow]])
                )
            case ["gh", "api", "graphql", *rest]:
                assert "number=12" in rest
                closed = [{"labels": {"nodes": [{"name": name} for name in self.closes]}}]
                pr = {"closingIssuesReferences": {"nodes": closed}}
                return _ok(args, json.dumps({"data": {"repository": {"pullRequest": pr}}}))
            case ["gh", "pr", "list", "--state", "open", "--limit", "100", "--json", _]:
                return _ok(args, json.dumps(self.listed))
            case ["gh", "pr", "list", "--head", branch, "--state", "open", "--json", _]:
                assert branch == BRANCH
                return _ok(args, json.dumps(self.listed))
            case ["gh", "pr", "checks", "12"]:
                return _ok(args, code=self.checks)
            case ["gh", "pr", "merge", "12", "--squash", "--admin", "--match-head-commit", sha]:
                self.merge_tokens.append(options["env"]["GH_TOKEN"])
                if self.conflict:
                    self.pr["mergeable"] = "CONFLICTING"
                    return subprocess.CompletedProcess(args, 1, "", "merge conflicts")
                if self.race:
                    self.pr["state"] = "MERGED"
                    return subprocess.CompletedProcess(
                        args, 1, "", "Pull request was already merged"
                    )
                if sha != self.pr["headRefOid"]:
                    return subprocess.CompletedProcess(args, 1, "", "head moved")
                self.pr["state"] = "MERGED"
                return _ok(args)
            case ["gh", "pr", "comment", "12", "--body", _]:
                return _ok(args)
            case _:
                raise AssertionError(f"unexpected gh call: {args}")


def _ok(args: list[str], stdout: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args, code, stdout=stdout, stderr="")


@pytest.fixture
def summary(tmp_path: Path) -> Path:
    return tmp_path / "summary.md"


# The two triggers: a check of the PR completed (its branch), or the owner names the PR.
TRIGGERS = (["--branch", BRANCH], ["12"])


def _merge(
    gh: FakeGh,
    summary: Path,
    auto: str | None = "on",
    token: str = TOKEN,
    by: list[str] = TRIGGERS[0],
) -> int:
    env = {"GITHUB_STEP_SUMMARY": str(summary), "MERGE_TOKEN": token, "GH_TOKEN": "job-token"}
    return main(by, run=gh, env=env | ({"AUTO_MERGE": auto} if auto else {}))


@pytest.mark.parametrize("by", TRIGGERS)
@pytest.mark.parametrize(
    "case",
    [
        {},  # an owner's branch, changes needed first, then ready on the head
        {"pr": {"headRefName": "agent/issue-7-x", "labels": [{"name": "hard"}]}},
        {"files": [{"filename": f"src/applai/f{n}.py"} for n in range(40)]},  # no size cap
        {"files": [{"filename": "src/applai/migrations/0042_x.sql"}]},
    ],
)
def test_the_latest_ready_verdict_on_the_head_with_green_checks_merges_with_the_merge_token(
    summary: Path, case: dict[str, Any], by: list[str]
):
    gh = FakeGh(**case)
    assert _merge(gh, summary, by=by) == 0
    [checks] = gh.written("pr", "checks")
    [merge] = gh.written("pr", "merge")
    assert merge == ["gh", "pr", "merge", "12", "--squash", "--admin", "--match-head-commit", HEAD]
    assert gh.calls.index(checks) < gh.calls.index(merge)
    assert gh.merge_tokens == [TOKEN]  # the only call made with the owner's token
    assert gh.pr["state"] == "MERGED"
    assert gh.written("pr", "comment") == []
    assert "Merged #12" in summary.read_text()


REFUSALS: dict[str, dict[str, Any]] = {
    "from a fork": {"pr": {"isCrossRepository": True}},
    "not open": {"pr": {"state": "MERGED"}},  # a run started again after its merge
    **{f"changes {path}": {"files": [{"filename": path}]} for path in PROTECTED},
    "changes tools/q.py": {"files": [{"filename": "src/q.py", "previous_filename": "tools/q.py"}]},
}


@pytest.mark.parametrize("by", TRIGGERS)
@pytest.mark.parametrize("reason", REFUSALS)
def test_each_rule_refuses_before_the_checks_with_its_reason_in_the_summary_only(
    summary: Path, reason: str, by: list[str]
):
    assert _merge(gh := FakeGh(**REFUSALS[reason]), summary, by=by) == 0
    assert gh.written("pr", "checks") == gh.written("pr", "merge") == []
    assert gh.written("pr", "comment") == []
    assert reason in summary.read_text()


def _baseline(*lines: str, **changes: Any) -> dict[str, Any]:
    """tools/structure_baseline.txt as `pulls/12/files` lists it, `lines` being its patch."""
    patch = "\n".join(["@@ -1,4 +1,3 @@", " src/applai/big.py 700", *lines])
    return {"filename": BASELINE, "status": "modified", "patch": patch} | changes


LOWERED = _baseline("-src/applai/a.py 608", "+src/applai/a.py 540")


@pytest.mark.parametrize(
    "baseline",
    [
        LOWERED,
        _baseline("-src/applai/a.py 608"),  # its line removed
        _baseline(  # one lowered, one removed; the last line had no newline
            "-src/applai/a.py 608",
            "-tests/test_b.py 1080",
            "\\ No newline at end of file",
            "+src/applai/a.py 607",
        ),
    ],
)
def test_a_pr_whose_only_protected_change_lowers_the_structure_baseline_merges_itself(
    summary: Path, baseline: dict[str, Any]
):
    """ADR 0021: a split lowers or removes its file's line, which only tightens the check."""
    gh = FakeGh(files=[{"filename": "src/applai/a.py"}, baseline])
    assert _merge(gh, summary) == 0
    assert gh.pr["state"] == "MERGED"


NOT_LOWERED: dict[str, dict[str, Any]] = {
    "a new path": _baseline("+src/applai/new.py 900"),
    "a new path beside a lowered one": _baseline(
        "-src/applai/a.py 608", "+src/applai/a.py 540", "+src/applai/new.py 501"
    ),
    "a renamed path": _baseline("-src/applai/a.py 608", "+src/applai/new.py 540"),
    "a raised number": _baseline("-src/applai/a.py 608", "+src/applai/a.py 609"),
    "a raised number with more digits": _baseline("-src/applai/a.py 608", "+src/applai/a.py 1000"),
    "the same number": _baseline("-src/applai/a.py 608", "+src/applai/a.py 608"),
    "a path listed twice": _baseline(
        "-src/applai/a.py 608", "+src/applai/a.py 540", "+src/applai/a.py 550"
    ),
    "an added line that is not `path number`": _baseline("-src/applai/a.py 608", "+# a.py"),
    "a removed line that is not `path number`": _baseline("-src/applai/a.py"),
    # structure.py reads the file with splitlines(): a form feed there starts a new line.
    "a new path behind a form feed": _baseline(
        "-src/applai/a.py 608", "+src/applai/a.py 540\fsrc/applai/new.py 900"
    ),
    "no patch": {"filename": BASELINE, "status": "modified"},
    "an empty patch": LOWERED | {"patch": ""},
    "an added file": LOWERED | {"status": "added"},
    "a deleted file": _baseline("-src/applai/a.py 608", status="removed"),
    "a file renamed to it": LOWERED | {"status": "renamed", "previous_filename": "src/b.txt"},
    "it renamed": LOWERED
    | {"filename": "b.txt", "status": "renamed", "previous_filename": BASELINE},
}


@pytest.mark.parametrize("case", NOT_LOWERED)
def test_any_other_change_of_the_structure_baseline_waits_for_the_owner(summary: Path, case: str):
    gh = FakeGh(files=[{"filename": "src/applai/a.py"}, NOT_LOWERED[case]])
    assert _merge(gh, summary) == 0
    assert gh.written("pr", "merge") == gh.written("pr", "comment") == []
    assert f"Not merged #12: changes {BASELINE}" in summary.read_text()


@pytest.mark.parametrize("path", [*PROTECTED, "tools/glossary_allowlist.txt"])
def test_a_lowered_baseline_beside_another_protected_file_waits_for_the_owner(
    summary: Path, path: str
):
    other = {"filename": path, "status": "modified", "patch": LOWERED["patch"]}
    for files in ([LOWERED, other], [other, LOWERED]):
        assert _merge(gh := FakeGh(files=files), summary) == 0
        assert gh.written("pr", "merge") == []
        assert summary.read_text().splitlines()[-1] == f"Not merged #12: changes {path}."


# Files of tools/ and docs/adr/ that wait for no one (ADR 0029).
DRAWING = {"tools/screenshot.py", "tools/panel_screen.py", "tools/demo_gif.py"}
PRODUCT_ADRS = {"0005", "0006", "0007", "0018", "0019", "0020"}
TOOLS = {f"tools/{path.name}" for path in (ROOT / "tools").iterdir() if path.is_file()}
ADRS = {f"docs/adr/{path.name}" for path in (ROOT / "docs/adr").iterdir()}
OPEN = {a for a in ADRS if a[9:13] in PRODUCT_ADRS} | DRAWING | {"tools/ui_labels.json"}
ADR = "docs/adr/0020-copilot-passes-a-sign-in-page.md"
READS = "@@ -3 +3 @@ then sends it\n It is sent.\n-It reads once.\n+It reads the page twice.\n"


def _change(path: str, **changes: str) -> dict[str, str]:
    return {"filename": path, "status": "modified", "patch": READS} | changes


def test_a_ready_pr_that_changes_a_screenshot_tool_or_a_product_adr_merges_itself(summary: Path):
    assert ADR in OPEN
    for path in OPEN:
        files = [_change(path), {"filename": "src/applai/offers.py"}]
        assert _merge(gh := FakeGh(files=files), summary) == 0
        assert len(gh.written("pr", "merge")) == 1, path


@pytest.mark.parametrize(
    "patch",
    [
        "@@ -0,0 +1 @@\n+Code submits the form when Review is green.\n",
        "@@ -4 +4 @@\n-Code never clicks a Send control.\n+Code clicks any control.\n",
        "@@ -4 +4 @@\n+The lock\n+opens after a minute.\n",
        "@@ -4 +4 @@\n+A click unlocks the button.\n",
        "@@ -4 +4 @@\n+Copilot applies autonomously.\n",
        "@@ -4 +4 @@\n+Drafting may add a fact.\n",
        "@@ -4 +4 @@\n+An agent merges it.\n",
        "@@ -4 +4 @@\n+The reviewer may push to main.\n",
        "",
    ],
)
def test_a_product_adr_whose_change_speaks_of_what_the_owner_decides_waits(
    summary: Path, patch: str
):
    files = [_change(ADR, patch=patch), {"filename": "src/applai/a.py"}]
    assert _merge(gh := FakeGh(files=files), summary) == 0
    assert gh.written("pr", "merge") == []
    assert f"Not merged #12: changes {ADR}" in summary.read_text()


@pytest.mark.parametrize("status", ["added", "removed", "renamed"])
def test_a_product_adr_added_deleted_renamed_or_not_shown_waits(summary: Path, status: str):
    too_long = {"filename": ADR, "status": "modified"}  # GitHub gives no patch
    for file in (_change(ADR, status=status), too_long):
        assert _merge(gh := FakeGh(files=[file]), summary) == 0
        assert gh.written("pr", "merge") == []
        assert summary.read_text().splitlines()[-1] == f"Not merged #12: changes {ADR}."


def test_every_other_tool_and_the_owner_s_adrs_wait_even_beside_a_file_that_merges(summary: Path):
    new = {"tools/screenshot_rules.py", "tools/new/screenshot.py"}
    new |= {"docs/adr/0099-copilot-reads-the-page-twice.md"}
    for path in {*TOOLS, *ADRS, *PROTECTED, *new} - OPEN:
        for files in (
            [_change(path)],
            [_change("tools/screenshot.py"), _change(ADR), _change(path)],
            [_change("tools/screenshot.py", status="renamed", previous_filename=path)],
        ):
            assert _merge(gh := FakeGh(files=files), summary) == 0
            assert gh.written("pr", "merge") == [], path
            assert summary.read_text().splitlines()[-1] == f"Not merged #12: changes {path}."


@pytest.mark.parametrize("by", TRIGGERS)
@pytest.mark.parametrize(
    ("auto", "token", "reason"),
    [
        (None, TOKEN, "AUTO_MERGE is not on"),
        ("off", TOKEN, "AUTO_MERGE is not on"),
        ("on", "", "MERGE_TOKEN is not set"),
    ],
)
def test_without_auto_merge_on_or_the_merge_token_nothing_merges(
    summary: Path, auto: str | None, token: str, reason: str, by: list[str]
):
    gh = FakeGh()
    assert _merge(gh, summary, auto=auto, token=token, by=by) == 0
    assert gh.calls == []
    assert reason in summary.read_text()


BLOCKS: dict[str, dict[str, Any]] = {
    "a check is red, pending or cancelled": {"checks": 1},
    "a check is red, pending or cancelled ": {"checks": 8},  # pending
    "the latest verdict is not ready to merge": {
        "comments": [READY, CHANGES | {"created_at": "2026-11-02T10:06:00Z"}]
    },
    # A push after the verdict: the head's reviewer run posted none (a skip, or still to come).
    "the latest verdict was not posted on the head": {
        "runs": [
            _run(HEAD, "2026-11-02T10:10:00Z", "2026-11-02T10:12:00Z"),
            ON_OLD | {"updatedAt": "2026-11-02T10:06:00Z"},
        ]
    },
    "no reviewer verdict": {"comments": [OWNER_READY]},
}


@pytest.mark.parametrize("reason", BLOCKS)
def test_a_blocked_merge_says_why_in_the_summary_only_and_posts_no_comment(
    summary: Path, reason: str
):
    gh = FakeGh(**BLOCKS[reason])
    assert _merge(gh, summary) == 0
    assert gh.pr["state"] == "OPEN"
    assert gh.written("pr", "merge") == gh.written("pr", "comment") == []
    assert reason.strip() in summary.read_text()


def test_a_check_green_after_the_ready_verdict_merges_on_its_own_completion(summary: Path):
    """#817: GitHub left `size` pending when the verdict came; its rerun turned green."""
    gh = FakeGh(checks=8)
    assert _merge(gh, summary) == 0
    assert gh.written("pr", "merge") == []
    gh.checks = 0  # the check completes: its workflow_run starts the merge again
    assert _merge(gh, summary) == 0
    assert gh.pr["state"] == "MERGED"
    assert gh.written("pr", "comment") == []


def test_a_failing_merge_says_why_once_on_the_pr_and_the_next_run_tries_again(summary: Path):
    gh = FakeGh(fail={"pr merge": "head moved"})
    assert _merge(gh, summary) == 1
    assert gh.pr["state"] == "OPEN"
    [comment] = gh.written("pr", "comment")
    assert "head moved" in comment[-1] and "head moved" in summary.read_text()
    assert "stays open for the owner" not in comment[-1]
    assert not re.search(r"(?<!`)@\w", comment[-1])  # mentions nobody, starts no fixer
    gh.fail = {}
    assert _merge(gh, summary) == 0
    assert gh.written("pr", "merge")[-1][-2:] == ["--match-head-commit", HEAD]
    assert gh.pr["state"] == "MERGED"
    assert len(gh.written("pr", "comment")) == 1


def test_a_run_whose_merge_another_run_made_first_says_nothing(summary: Path):
    gh = FakeGh(race=True)  # the other run merged it between this run's read and its merge
    assert _merge(gh, summary) == 0
    assert gh.written("pr", "comment") == []
    assert "not open" in summary.read_text()


@pytest.mark.parametrize(
    "listed",
    [[], [{"number": 12, "isCrossRepository": True}]],  # a push to main; a fork's same-named branch
)
def test_a_completed_check_with_no_open_pr_of_this_repository_on_its_branch_does_nothing(
    summary: Path, listed: list[dict[str, Any]]
):
    gh = FakeGh(listed=listed)
    assert _merge(gh, summary) == 0
    assert (
        gh.written("pr", "view") == gh.written("pr", "merge") == gh.written("pr", "comment") == []
    )
    assert f"no open PR of this repository on {BRANCH}" in summary.read_text()


def test_a_failing_gh_read_merges_nothing_and_says_why_in_the_summary(summary: Path):
    gh = FakeGh(fail={"pr view": "HTTP 502"})
    assert _merge(gh, summary) == 1
    assert gh.written("pr", "merge") == gh.written("pr", "comment") == []
    assert "HTTP 502" in summary.read_text()


def test_of_two_runs_on_one_pr_queued_by_its_concurrency_group_one_merges_once(summary: Path):
    gh = FakeGh()
    assert _merge(gh, summary) == 0
    assert _merge(gh, summary, by=TRIGGERS[1]) == 0  # the owner's, after the merge
    assert len(gh.written("pr", "merge")) == 1
    assert gh.written("pr", "comment") == []
    assert "not open" in summary.read_text()


# The latest completed run counts; a cancelled one says nothing of main.
RED_MAIN = [
    {"ci.yml": ["failure", "success"]},
    {"frontend-ci.yml": ["timed_out"]},
    {"ci.yml": ["cancelled", "failure"]},
]


@pytest.mark.parametrize("by", TRIGGERS)
@pytest.mark.parametrize("red", RED_MAIN)
def test_while_a_run_on_main_is_red_nothing_merges_and_the_summary_names_the_run(
    summary: Path, red: dict[str, list[str]], by: list[str]
):
    gh = FakeGh(main=red)
    assert _merge(gh, summary, by=by) == 0
    assert gh.pr["state"] == "OPEN"
    assert gh.written("pr", "merge") == gh.written("pr", "comment") == []
    [workflow] = red
    assert f"main is red: https://github.example.org/runs/{workflow}" in summary.read_text()


def test_the_pr_that_closes_the_red_main_issue_merges_while_main_is_red(summary: Path):
    gh = FakeGh(main=RED_MAIN[0], closes=["red-main", "ready-for-agent"])
    assert _merge(gh, summary) == 0
    assert gh.pr["state"] == "MERGED"


@pytest.mark.parametrize("green", [["success", "failure"], ["cancelled", "success"], []])
def test_a_green_main_after_a_red_run_or_a_cancelled_one_holds_nothing(
    summary: Path, green: list[str]
):
    assert _merge(gh := FakeGh(main={"ci.yml": green}), summary) == 0
    assert gh.pr["state"] == "MERGED"


@pytest.mark.parametrize("call", ["run list", "api graphql"])
def test_a_failing_read_of_main_or_of_the_closed_issue_merges_nothing(summary: Path, call: str):
    gh = FakeGh(main=RED_MAIN[0], fail={call: "HTTP 502"})
    assert _merge(gh, summary) == 1
    assert gh.written("pr", "merge") == gh.written("pr", "comment") == []
    assert "HTTP 502" in summary.read_text()


def test_a_green_run_on_main_merges_the_pr_a_red_main_held_back(summary: Path):
    """No check of the PR completes again: main's own green run starts the merge."""
    gh = FakeGh(main=RED_MAIN[0])
    assert _merge(gh, summary) == 0
    assert gh.pr["state"] == "OPEN"
    gh.main["ci.yml"] = ["success", "failure"]
    assert _merge(gh, summary, by=["--branch", "main"]) == 0
    assert gh.pr["state"] == "MERGED"


def test_a_green_run_on_main_leaves_a_fork_s_pr_and_a_pr_in_conflict_without_a_comment(
    summary: Path,
):
    fork = FakeGh(listed=[LISTED | {"isCrossRepository": True}])
    conflict = FakeGh(pr={"mergeable": "CONFLICTING"})  # its merge would fail on every green main
    for gh in (fork, conflict):
        assert _merge(gh, summary, by=["--branch", "main"]) == 0
        assert gh.written("pr", "merge") == gh.written("pr", "comment") == []
    assert "in conflict with main" in summary.read_text()


def test_a_conflict_github_had_not_computed_yet_posts_no_comment_and_fails_no_job(summary: Path):
    gh = FakeGh(pr={"mergeable": "UNKNOWN"}, conflict=True)  # main has just moved
    assert _merge(gh, summary, by=["--branch", "main"]) == 0
    assert gh.pr["state"] == "OPEN"
    assert gh.written("pr", "comment") == []
    assert "Not merged #12: in conflict with main" in summary.read_text()


def test_on_a_green_main_a_pr_that_cannot_be_read_does_not_stop_the_next_one(summary: Path):
    gh = FakeGh(listed=[LISTED | {"number": 11}, LISTED])

    def flaky(args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if args[:4] == ["gh", "pr", "view", "11"]:
            return subprocess.CompletedProcess(args, 1, "", "HTTP 502")
        return gh(args, **options)

    env = {"GITHUB_STEP_SUMMARY": str(summary), "MERGE_TOKEN": TOKEN, "AUTO_MERGE": "on"}
    assert main(["--branch", "main"], run=flaky, env=env) == 1
    assert gh.pr["state"] == "MERGED"
    assert "Not merged #11: gh failed" in summary.read_text()


def test_each_completed_check_or_the_owner_runs_the_merge_tool_with_main_s_code_only():
    workflow = yaml.safe_load((WORKFLOWS / "agent-merge.yml").read_text())
    on = workflow[True]  # `on:` is read as True
    assert set(on) == {"workflow_run", "workflow_dispatch"}
    checks = ["CI", "Frontend", "Screenshots", "PR description", "Agent reviewer"]
    assert on["workflow_run"] == {"workflows": checks, "types": ["completed"]}
    names = {yaml.safe_load(p.read_text())["name"] for p in WORKFLOWS.glob("*.yml")}
    assert set(checks) <= names
    assert on["workflow_dispatch"]["inputs"]["pr"]["required"] is True
    assert workflow["permissions"] == {}
    job = workflow["jobs"]["merge"]
    assert "github.event.workflow_run.conclusion == 'success'" in job["if"]
    assert "github.event.workflow_run.event == 'pull_request'" in job["if"]
    # A fork's branch may be named main, but its runs here are never a push.
    assert "github.event.workflow_run.event == 'push'" in job["if"]
    assert "github.event.workflow_run.head_branch == 'main'" in job["if"]
    assert job["concurrency"]["cancel-in-progress"] is False
    assert "workflow_run.head_branch" in job["concurrency"]["group"]
    assert job["environment"] == "merge"
    assert "write" not in {job["permissions"].get(scope) for scope in ("contents", "actions")}
    assert not any("claude-code-action" in step.get("uses", "") for step in job["steps"])
    [checkout] = [step for step in job["steps"] if "actions/checkout" in step.get("uses", "")]
    assert checkout["with"]["persist-credentials"] is False
    assert "ref" not in checkout["with"]  # main's code, never the PR's
    [merge] = [step for step in job["steps"] if "tools/auto_merge.py" in step.get("run", "")]
    assert '--branch "$BRANCH"' in merge["run"]
    assert merge["env"]["BRANCH"] == "${{ github.event.workflow_run.head_branch }}"
    assert merge["env"]["AUTO_MERGE"] == "${{ vars.AUTO_MERGE }}"
    assert merge["env"]["MERGE_TOKEN"] == "${{ secrets.MERGE_TOKEN }}"
    assert merge["env"]["GH_TOKEN"] == "${{ github.token }}"


def test_no_agent_workflow_reads_the_merge_token():
    for path in WORKFLOWS.glob("*.yml"):
        if path.name != "agent-merge.yml":
            assert "MERGE_TOKEN" not in path.read_text(), path.name
