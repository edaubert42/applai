"""auto_merge.py: a PR whose latest verdict is ready on its head merges itself (ADR 0010, 0015).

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

WORKFLOWS = Path(__file__).parents[1] / ".github/workflows"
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
PROTECTED = (".github/a.yml", "tools/a.py", "docs/adr/a.md", "CLAUDE.md", "src/CLAUDE.md")


class FakeGh:
    """Stands in for GitHub: serves PR 12, records what it writes and with which token."""

    def __init__(self, **changes: Any) -> None:
        self.pr: dict[str, Any] = {"state": "OPEN", "headRefName": "feature/offer-url"}
        self.pr |= {"headRefOid": HEAD, "isCrossRepository": False} | changes.pop("pr", {})
        self.comments = changes.pop("comments", [CHANGES, READY])
        self.runs = changes.pop("runs", [ON_HEAD, ON_OLD])
        self.files = changes.pop("files", [{"filename": "src/applai/offers.py"}])
        self.checks: int | None = changes.pop("checks", 0)  # None: still running at the deadline
        self.fail: dict[str, str] = changes.pop("fail", {})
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
            case ["gh", "pr", "checks", "12", "--watch", *_]:
                if self.checks is None:
                    raise subprocess.TimeoutExpired(args, options["timeout"])
                return _ok(args, code=self.checks)
            case ["gh", "pr", "merge", "12", "--squash", "--admin", "--match-head-commit", sha]:
                self.merge_tokens.append(options["env"]["GH_TOKEN"])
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


def _merge(gh: FakeGh, summary: Path, auto: str | None = "on", token: str = TOKEN) -> int:
    env = {"GITHUB_STEP_SUMMARY": str(summary), "MERGE_TOKEN": token, "GH_TOKEN": "job-token"}
    return main(["12"], run=gh, env=env | ({"AUTO_MERGE": auto} if auto else {}))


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
    summary: Path, case: dict[str, Any]
):
    gh = FakeGh(**case)
    assert _merge(gh, summary) == 0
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


@pytest.mark.parametrize("reason", REFUSALS)
def test_each_rule_refuses_before_the_checks_with_its_reason_in_the_summary_only(
    summary: Path, reason: str
):
    assert _merge(gh := FakeGh(**REFUSALS[reason]), summary) == 0
    assert gh.written("pr", "checks") == gh.written("pr", "merge") == []
    assert gh.written("pr", "comment") == []
    assert reason in summary.read_text()


@pytest.mark.parametrize(
    ("auto", "token", "reason"),
    [
        (None, TOKEN, "AUTO_MERGE is not on"),
        ("off", TOKEN, "AUTO_MERGE is not on"),
        ("on", "", "MERGE_TOKEN is not set"),
    ],
)
def test_without_auto_merge_on_or_the_merge_token_nothing_merges(
    summary: Path, auto: str | None, token: str, reason: str
):
    gh = FakeGh()
    assert _merge(gh, summary, auto=auto, token=token) == 0
    assert gh.calls == []
    assert reason in summary.read_text()


BLOCKS: dict[str, dict[str, Any]] = {
    "a check is red, pending or cancelled": {"checks": 1},
    "the checks did not finish within 30 minutes": {"checks": None},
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
    # A push landed between the read and the merge: --match-head-commit refuses it.
    "the merge failed: head moved": {"fail": {"pr merge": "head moved"}},
}


@pytest.mark.parametrize("reason", BLOCKS)
def test_each_blocking_case_leaves_the_pr_open_with_one_comment_saying_why(
    summary: Path, reason: str
):
    gh = FakeGh(**BLOCKS[reason])
    assert _merge(gh, summary) == 1
    assert gh.pr["state"] == "OPEN"
    [comment] = gh.written("pr", "comment")
    assert reason in comment[-1]
    assert not re.search(r"(?<!`)@\w", comment[-1])  # mentions nobody, starts no fixer
    assert reason in summary.read_text()


def test_a_failing_gh_read_merges_nothing_and_says_why_in_the_summary(summary: Path):
    gh = FakeGh(fail={"pr view": "HTTP 502"})
    assert _merge(gh, summary) == 1
    assert gh.written("pr", "merge") == gh.written("pr", "comment") == []
    assert "HTTP 502" in summary.read_text()


def test_a_run_started_again_after_the_merge_merges_nothing_twice(summary: Path):
    gh = FakeGh()
    assert _merge(gh, summary) == 0
    assert _merge(gh, summary) == 0
    assert len(gh.written("pr", "merge")) == 1
    assert "not open" in summary.read_text()


def test_a_ready_verdict_runs_the_merge_tool_without_a_model_with_the_token_of_a_main_only_env():
    workflow = yaml.safe_load((WORKFLOWS / "agent-merge.yml").read_text())
    assert workflow[True] == {"issue_comment": {"types": ["created"]}}  # `on:` is read as True
    assert workflow["permissions"] == {}
    job = workflow["jobs"]["merge"]
    assert "github.event.issue.pull_request" in job["if"]
    assert "github.event.comment.user.login == 'claude[bot]'" in job["if"]
    assert "startsWith(github.event.comment.body, 'Verdict: ready to merge')" in job["if"]
    assert job["concurrency"]["cancel-in-progress"] is False
    assert job["environment"] == "merge"
    assert "write" not in {job["permissions"].get(scope) for scope in ("contents", "actions")}
    assert not any("claude-code-action" in step.get("uses", "") for step in job["steps"])
    [checkout] = [step for step in job["steps"] if "actions/checkout" in step.get("uses", "")]
    assert checkout["with"]["persist-credentials"] is False
    [merge] = [step for step in job["steps"] if "tools/auto_merge.py" in step.get("run", "")]
    assert merge["env"]["AUTO_MERGE"] == "${{ vars.AUTO_MERGE }}"
    assert merge["env"]["MERGE_TOKEN"] == "${{ secrets.MERGE_TOKEN }}"
    assert merge["env"]["GH_TOKEN"] == "${{ github.token }}"


def test_no_agent_workflow_reads_the_merge_token():
    for path in WORKFLOWS.glob("*.yml"):
        if path.name != "agent-merge.yml":
            assert "MERGE_TOKEN" not in path.read_text(), path.name
