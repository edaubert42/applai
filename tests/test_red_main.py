"""red_main.py: a red run of CI or Frontend on main opens one issue and starts the coder on it
(ADR 0022, 0029).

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
BOT = "github-actions[bot]"
OWNER = "owner-example"
OPENED = "2026-11-02T10:00:00Z"  # when the issue was opened
RUN = {
    "GITHUB_REPOSITORY_OWNER": OWNER,
    "RUN_NAME": "CI",
    "RUN_URL": "https://github.example.org/example/applai/actions/runs/7",
    "RUN_SHA": SHA,
}


class FakeGh:
    """Stands in for GitHub: keeps the issues opened with their labels and body, and the coders
    started; a coder pushes its branch only once it has built the repair (`pushed`)."""

    def __init__(self) -> None:
        self.issues: list[dict[str, Any]] = []
        self.started: list[int] = []
        self.labeled: list[dict[str, str]] = []  # the coder's runs that a label started
        self.pushed = False
        self.fail: str | None = None  # the command that fails

    def label(self, number: int, event: str, by: str) -> None:
        change = {"event": event, "actor": {"login": by}, "label": {"name": "ready-for-agent"}}
        self.issues[number - 1]["events"].append(change)

    def __call__(self, args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if self.fail == " ".join(args[1:3]):
            return subprocess.CompletedProcess(args, 1, "", "HTTP 502")
        match args:
            case ["gh", "issue", "list", "--label", "red-main", "--state", "open", "--json", _]:
                found = [
                    {"number": i["number"], "createdAt": OPENED} for i in self.issues if i["open"]
                ]
                return subprocess.CompletedProcess(args, 0, json.dumps(found), "")
            case ["gh", "issue", "create", "--title", title, *labels, "--body-file", "-"]:
                assert labels == ["--label", "red-main", "--label", "ready-for-agent"]
                number = len(self.issues) + 1
                issue: dict[str, Any] = {"number": number, "title": title, "body": options["input"]}
                self.issues.append(issue | {"open": True, "events": []})
                self.label(number, "labeled", BOT)
                url = f"https://github.example.org/i/{number}\n"
                return subprocess.CompletedProcess(args, 0, url, "")
            case ["gh", "workflow", "run", "agent-coder.yml", "-f", which]:
                self.started.append(int(which.removeprefix("issue=")))
                return subprocess.CompletedProcess(args, 0, "", "")
            case ["gh", "run", "list", "--workflow", "agent-coder.yml", "--event", event, *rest]:
                asked = dict(zip(rest[::2], rest[1::2], strict=True))
                names = [f"Coder on issue {number}:" for number in self.started]
                runs = [_coder(name) for name in names]
                listed = {"workflow_dispatch": runs, "issues": self.labeled}[event]
                since = asked.get("--created", ">=").removeprefix(">=")
                kept = [r for r in listed if r["createdAt"] >= since][: int(asked["--limit"])]
                return subprocess.CompletedProcess(args, 0, json.dumps(kept), "")
            case ["gh", "api", *_, path] if path.endswith("/events?per_page=100"):
                events = self.issues[int(path.split("/")[4]) - 1]["events"]
                return subprocess.CompletedProcess(args, 0, "\n".join(map(json.dumps, events)), "")
            case ["gh", "api", path] if "/matching-refs/" in path:
                number = int(path.split("/agent/issue-")[1].rstrip("-"))
                refs = [{"ref": f"refs/heads/agent/issue-{number}-repair"}] if self.pushed else []
                return subprocess.CompletedProcess(args, 0, json.dumps(refs), "")
            case ["gh", "api", *_, path] if path.endswith("/comments?per_page=100"):
                return subprocess.CompletedProcess(args, 0, "", "")
            case ["gh", "api", path]:
                issue = self.issues[int(path.split("/")[4]) - 1]
                shown = {"state": "open" if issue["open"] else "closed", "body": issue["body"]}
                shown |= {"user": {"login": BOT}, "labels": [{"name": "red-main"}]}
                return subprocess.CompletedProcess(args, 0, json.dumps(shown), "")
            case _:
                raise AssertionError(f"unexpected gh call: {args}")


def _coder(title: str, conclusion: str = "", created: str = "2026-11-02T10:01:00Z"):
    return {"displayTitle": title, "conclusion": conclusion, "createdAt": created}


def test_a_red_run_on_main_opens_one_issue_naming_the_run_and_the_commit():
    gh = FakeGh()
    assert main(run=gh, env=RUN) == 0
    [issue] = gh.issues
    assert "CI" in issue["title"]
    assert RUN["RUN_URL"] in issue["body"] and SHA in issue["body"]
    assert "gh run view 7 --log-failed" in issue["body"]
    assert "flaky" in issue["body"] and "never by skipping" in issue["body"]
    assert gh.started == [issue["number"]]


def test_a_second_red_run_opens_no_other_issue_while_the_first_is_open():
    gh = FakeGh()
    for name in ("CI", "Frontend"):
        assert main(run=gh, env=RUN | {"RUN_NAME": name}) == 0
    assert len(gh.issues) == 1
    assert gh.started == [1]
    gh.issues[0]["open"] = False  # repaired, then main turns red again
    assert main(run=gh, env=RUN) == 0
    assert len(gh.issues) == 2
    assert gh.started == [1, 2]


def test_a_red_run_never_starts_a_second_coder_while_the_first_builds_or_asks_or_has_pushed(
    capsys: pytest.CaptureFixture[str],
):
    gh = FakeGh()
    gh.started = [11]  # the coder of another issue
    for pushed in (False, False, True):
        gh.pushed = pushed
        assert main(run=gh, env=RUN) == 0
    assert gh.started == [11, 1]
    assert "Coder not started on #1: it started already" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("number", "conclusion", "started"),
    [(1, "", []), (1, "success", []), (1, "skipped", [1]), (11, "", [1])],
)
def test_a_coder_the_owner_s_label_started_is_not_started_again_by_the_next_red_run(
    number: int, conclusion: str, started: list[int]
):
    gh = FakeGh()
    gh.fail = "workflow run"
    assert main(run=gh, env=RUN) == 1
    gh.fail = None
    # Another label than `ready-for-agent` makes a run too: its job is skipped.
    label_run = _coder(f"Coder on issue {number}: CI: CI is red on main", conclusion)
    # Newest first: each label put since on any issue made a run.
    later = _coder("Coder on issue 12: A label", "skipped", "2026-11-02T11:00:00Z")
    gh.labeled = [later] * 900 + [label_run]
    assert main(run=gh, env=RUN) == 0
    assert gh.started == started


def test_a_start_that_failed_turns_the_job_red_and_the_next_run_starts_the_coder_once(
    capsys: pytest.CaptureFixture[str],
):
    gh = FakeGh()
    gh.fail = "workflow run"
    assert main(run=gh, env=RUN) == 1
    assert (len(gh.issues), gh.started) == (1, [])
    assert "Coder not started on #1: gh failed: HTTP 502" in capsys.readouterr().out
    gh.fail = None
    assert main(run=gh, env=RUN) == main(run=gh, env=RUN) == 0
    assert (len(gh.issues), gh.started) == (1, [1])


def test_an_issue_whose_label_the_owner_removed_starts_nothing(capsys: pytest.CaptureFixture[str]):
    gh = FakeGh()
    gh.fail = "workflow run"
    assert main(run=gh, env=RUN) == 1
    gh.fail = None
    gh.label(1, "unlabeled", OWNER)
    assert main(run=gh, env=RUN) == 0
    assert gh.started == []
    assert "Coder not started on #1: not labeled ready-for-agent" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["issue list", "issue create"])
def test_a_github_failure_fails_the_job_and_a_retry_opens_one_issue(
    command: str, capsys: pytest.CaptureFixture[str]
):
    gh = FakeGh()
    gh.fail = command
    assert main(run=gh, env=RUN) == 1
    assert gh.issues == gh.started == []
    assert "HTTP 502" in capsys.readouterr().out
    gh.fail = None
    assert main(run=gh, env=RUN) == main(run=gh, env=RUN) == 0
    assert len(gh.issues) == 1


def test_a_failing_read_of_the_coder_s_runs_starts_nothing_and_fails_the_job(
    capsys: pytest.CaptureFixture[str],
):
    gh = FakeGh()
    assert main(run=gh, env=RUN) == 0
    gh.fail = "run list"
    assert main(run=gh, env=RUN) == 1
    assert gh.started == [1]
    assert "Coder not started on #1: gh failed: HTTP 502" in capsys.readouterr().out


def test_every_run_of_the_coder_is_named_after_its_issue():
    """How red_main.py knows that one started."""
    workflow = yaml.safe_load((WORKFLOWS / "agent-coder.yml").read_text())
    named = "Coder on issue ${{ github.event.issue.number || inputs.issue }}:"
    assert workflow["run-name"] == f"{named} ${{{{ github.event.issue.title }}}}"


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
    rights = {"contents": "read", "issues": "write", "actions": "write", "pull-requests": "read"}
    assert job["permissions"] == rights
    [checkout] = [step for step in job["steps"] if "actions/checkout" in step.get("uses", "")]
    assert "ref" not in checkout["with"]
    [step] = [step for step in job["steps"] if "tools/red_main.py" in step.get("run", "")]
    assert set(RUN) - {"GITHUB_REPOSITORY_OWNER"} <= set(step["env"])  # a runner's own variable
