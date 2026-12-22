"""red_main.py: a red run of CI or Frontend on main opens one issue (ADR 0022).

GitHub is faked through `gh` (the network); the workflow is read at the path GitHub runs.
"""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from red_main import main

WORKFLOWS = Path(__file__).parents[1] / ".github/workflows"
SHA = "4f1c2b0a9d"
RUN = {
    "RUN_NAME": "CI",
    "RUN_URL": "https://github.example.org/example/applai/actions/runs/7",
    "RUN_SHA": SHA,
}


class FakeGh:
    """Stands in for GitHub: keeps the issues opened with their label and body."""

    def __init__(self) -> None:
        self.issues: list[dict[str, Any]] = []
        self.fail: str | None = None  # the command that fails

    def __call__(self, args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if self.fail == " ".join(args[1:3]):
            return subprocess.CompletedProcess(args, 1, "", "HTTP 502")
        match args:
            case ["gh", "issue", "list", "--label", "red-main", "--state", "open", "--json", _]:
                found = [{"number": i["number"]} for i in self.issues if i["open"]]
                return subprocess.CompletedProcess(args, 0, json.dumps(found), "")
            case ["gh", "issue", "create", "--title", title, "--label", "red-main", *rest]:
                assert rest == ["--body-file", "-"]
                issue = {"title": title, "body": options["input"], "open": True}
                self.issues.append(issue | {"number": len(self.issues) + 1})
                return subprocess.CompletedProcess(args, 0, "https://github.example.org/i/1\n", "")
            case _:
                raise AssertionError(f"unexpected gh call: {args}")


def test_a_red_run_on_main_opens_one_issue_naming_the_run_and_the_commit():
    gh = FakeGh()
    assert main(run=gh, env=RUN) == 0
    [issue] = gh.issues
    assert "CI" in issue["title"]
    assert RUN["RUN_URL"] in issue["body"] and SHA in issue["body"]
    assert "`ready-for-agent`" in issue["body"]


def test_a_second_red_run_opens_no_other_issue_while_the_first_is_open():
    gh = FakeGh()
    for name in ("CI", "Frontend"):
        assert main(run=gh, env=RUN | {"RUN_NAME": name}) == 0
    assert len(gh.issues) == 1
    gh.issues[0]["open"] = False  # repaired, then main turns red again
    assert main(run=gh, env=RUN) == 0
    assert len(gh.issues) == 2


@pytest.mark.parametrize("command", ["issue list", "issue create"])
def test_a_github_failure_fails_the_job_and_a_retry_opens_one_issue(
    command: str, capsys: pytest.CaptureFixture[str]
):
    gh = FakeGh()
    gh.fail = command
    assert main(run=gh, env=RUN) == 1
    assert gh.issues == []
    assert "HTTP 502" in capsys.readouterr().out
    gh.fail = None
    assert main(run=gh, env=RUN) == main(run=gh, env=RUN) == 0
    assert len(gh.issues) == 1


def test_only_a_red_push_run_on_main_starts_it_one_at_a_time_with_main_s_code():
    workflow = yaml.safe_load((WORKFLOWS / "red-main.yml").read_text())
    started = workflow[True]["workflow_run"]  # `on:` is read as True
    assert started["workflows"] == ["CI", "Frontend"]
    assert started["types"] == ["completed"] and started["branches"] == ["main"]
    names = {yaml.safe_load(p.read_text())["name"] for p in WORKFLOWS.glob("*.yml")}
    assert set(started["workflows"]) <= names
    assert workflow["permissions"] == {}
    [job] = workflow["jobs"].values()
    # On the job: on the workflow, a green run, skipped, would cancel a red one that waits.
    assert "concurrency" not in workflow
    assert job["concurrency"] == {"group": "red-main", "cancel-in-progress": False}
    assert "github.event.workflow_run.event == 'push'" in job["if"]  # never a fork's `main`
    # What tools/auto_merge.py holds the merges for: every conclusion but these two.
    for conclusion in ("success", "cancelled"):
        assert f"github.event.workflow_run.conclusion != '{conclusion}'" in job["if"]
    assert job["permissions"] == {"contents": "read", "issues": "write"}
    [checkout] = [step for step in job["steps"] if "actions/checkout" in step.get("uses", "")]
    assert "ref" not in checkout["with"]
    [step] = [step for step in job["steps"] if "tools/red_main.py" in step.get("run", "")]
    assert set(RUN) <= set(step["env"])
