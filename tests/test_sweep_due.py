"""The sweep also starts after CI's and the agents' runs, at most one sweep every 10 minutes.

GitHub's cron often skips agent-sweep.yml; activity starts it too. GitHub is faked through `gh`
(the network) with recorded sweep runs and their jobs; the workflows are read where GitHub runs.
"""

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml
from sweep_due import STEP, due

WORKFLOWS = Path(__file__).parents[1] / ".github/workflows"
SWEEP = WORKFLOWS / "agent-sweep.yml"
NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
CURRENT = 500


def _run(run_id: int, ago: timedelta, conclusion: str | None = "success") -> dict[str, Any]:
    """One sweep run as the REST API lists it, created `ago`."""
    status = "completed" if conclusion else "in_progress"
    created = (NOW - ago).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": run_id, "status": status, "conclusion": conclusion, "created_at": created}


class FakeGitHub:
    """Stands in for GitHub: the sweep's runs, filtered by `created` as the API does, and jobs."""

    def __init__(
        self,
        runs: list[dict[str, Any]],
        jobs: dict[int, dict[str, str]],
        no_restart: tuple[int, ...] = (),
    ) -> None:
        self.runs = [_run(CURRENT, timedelta(0), None), *runs]
        self.jobs = jobs  # run id -> job name -> conclusion
        self.no_restart = no_restart  # runs whose `sweep` job skipped the step that restarts agents
        self.fail = False
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        if self.fail:
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="HTTP 502")
        return subprocess.CompletedProcess(args, 0, stdout=self._serve(args), stderr="")

    def _serve(self, args: list[str]) -> str:
        match args:
            case ["gh", "api", "--paginate", "--jq", ".workflow_runs[]", path]:
                url = urlsplit(path)
                assert url.path == "repos/{owner}/{repo}/actions/workflows/agent-sweep.yml/runs"
                [created] = parse_qs(url.query)["created"]
                since = datetime.fromisoformat(created.removeprefix(">="))
                runs = [r for r in self.runs if datetime.fromisoformat(r["created_at"]) >= since]
                return "".join(f"{json.dumps(r)}\n" for r in sorted(runs, key=lambda r: -r["id"]))
            case ["gh", "api", "--paginate", "--jq", ".jobs[]", path]:
                run_id = int(path.split("/")[-2])
                assert run_id != CURRENT, "the current run is not its own last sweep"
                jobs = self.jobs.get(run_id, {})
                return "".join(f"{json.dumps(self._job(run_id, n, c))}\n" for n, c in jobs.items())
            case _:
                raise AssertionError(args)

    def _job(self, run_id: int, name: str, conclusion: str) -> dict[str, Any]:
        steps = [{"name": "Set up job", "conclusion": "success"}]
        if name == "sweep":
            restart = "skipped" if run_id in self.no_restart else conclusion
            steps.append({"name": STEP, "conclusion": restart})
        skipped = conclusion == "skipped"  # GitHub lists no step for a skipped job
        return {"name": name, "conclusion": conclusion, "steps": [] if skipped else steps}


def _due(github: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    status = due(github, CURRENT, NOW)
    return status, capsys.readouterr().out.strip()


def test_a_sweep_9_minutes_ago_skips_this_one_and_one_11_minutes_ago_does_not(
    capsys: pytest.CaptureFixture[str],
):
    recent = FakeGitHub(
        [_run(499, timedelta(minutes=9))], {499: {"due": "success", "sweep": "success"}}
    )
    assert _due(recent, capsys) == (0, "false")
    failed = FakeGitHub(
        [_run(499, timedelta(minutes=9), "failure")], {499: {"due": "success", "sweep": "failure"}}
    )
    assert _due(failed, capsys) == (0, "false")  # it swept, then a call failed
    older = FakeGitHub(
        [_run(499, timedelta(minutes=11))], {499: {"due": "success", "sweep": "success"}}
    )
    assert _due(older, capsys) == (0, "true")


def test_runs_that_skipped_or_were_cancelled_do_not_hold_the_sweep_back(
    capsys: pytest.CaptureFixture[str],
):
    # A run that skipped itself does not count: a steady stream of events never starves the sweep.
    github = FakeGitHub(
        [
            _run(499, timedelta(minutes=2)),
            _run(498, timedelta(minutes=4), "cancelled"),  # replaced while it waited
            _run(497, timedelta(minutes=6), "failure"),  # its throttle check failed
        ],
        {499: {"due": "success", "sweep": "skipped"}, 497: {"due": "failure", "sweep": "skipped"}},
    )
    assert _due(github, capsys) == (0, "true")


@pytest.mark.parametrize("sweep", ["success", "failure"])
def test_a_sweep_that_skipped_its_restarts_does_not_hold_the_next_one_back(
    capsys: pytest.CaptureFixture[str], sweep: str
):
    """Claude did not answer the probe (`success`), or what waits could not be read (`failure`)."""
    runs = [_run(499, timedelta(minutes=2), sweep)]
    github = FakeGitHub(runs, {499: {"due": "success", "sweep": sweep}}, no_restart=(499,))
    assert _due(github, capsys) == (0, "true")
    # One before it that did restart agents still holds the next one back.
    github.runs.append(_run(498, timedelta(minutes=9)))
    github.jobs[498] = {"due": "success", "sweep": "success"}
    assert _due(github, capsys) == (0, "false")


def test_a_failed_call_prints_no_decision_and_fails_so_the_next_event_tries_again(
    capsys: pytest.CaptureFixture[str],
):
    github = FakeGitHub([], {})
    github.fail = True
    status = due(github, CURRENT, NOW)
    out, err = capsys.readouterr()
    assert (status, out) == (1, "")  # the step fails, so the sweep job is skipped and shows red
    assert "gh failed" in err
    assert all(args[:2] == ["gh", "api"] and "POST" not in args for args in github.calls)
    github.fail = False
    assert _due(github, capsys) == (0, "true")


def test_ci_and_every_agent_run_but_the_sweep_s_own_start_the_sweep_and_the_cron_stays():
    workflow = yaml.safe_load(SWEEP.read_text())
    on = workflow[True]  # `on:` is read as True
    assert set(on) == {"schedule", "workflow_dispatch", "workflow_run"}
    assert on["schedule"][0]["cron"] == "17,47 * * * *"
    agents = {
        yaml.safe_load(path.read_text())["name"]
        for path in WORKFLOWS.glob("agent-*.yml")
        if path != SWEEP
    }
    assert "Agent coder" in agents
    trigger = on["workflow_run"]
    assert set(trigger["workflows"]) == {"CI", *agents}  # never its own: it would start itself
    assert trigger["types"] == ["completed"]
    assert trigger["branches"] == ["main", "agent/**"]


def test_runs_never_overlap_and_activity_sweeps_at_most_every_10_minutes_probe_first():
    workflow = yaml.safe_load(SWEEP.read_text())
    assert workflow["concurrency"] == {"group": "agent-sweep", "cancel-in-progress": False}
    due, sweep = workflow["jobs"]["due"], workflow["jobs"]["sweep"]
    assert due["if"] == "github.ref == 'refs/heads/main'"
    assert set(due["permissions"]) == {"actions", "contents"}
    assert due["permissions"]["actions"] == "read"
    check = next(s for s in due["steps"] if "tools/sweep_due.py" in s.get("run", ""))
    assert "workflow_run" in check["run"]  # the cron and a start by hand always sweep
    assert due["outputs"]["go"] == f"${{{{ steps.{check['id']}.outputs.go }}}}"
    assert sweep["needs"] == "due"
    assert sweep["if"] == "needs.due.outputs.go == 'true'"
    # The probe runs before any restart, so a quota outage never spends the 3/day cap.
    ids = [s.get("id") or s.get("run", "") for s in sweep["steps"]]
    restart = next(i for i, s in enumerate(ids) if "tools/questions.py sweep" in s)
    assert ids.index("probe") < ids.index("quota") < restart


def test_the_probe_accepts_the_two_bots_whose_activity_starts_the_sweep_and_no_other():
    steps = yaml.safe_load(SWEEP.read_text())["jobs"]["sweep"]["steps"]
    probe = next(s for s in steps if s.get("id") == "probe")
    # The agents act as claude[bot], and what GITHUB_TOKEN starts as github-actions[bot].
    assert probe["with"]["allowed_bots"] == "claude[bot],github-actions[bot]"


def test_the_step_that_says_a_sweep_swept_is_the_one_that_restarts_agents():
    steps = yaml.safe_load(SWEEP.read_text())["jobs"]["sweep"]["steps"]
    [step] = [s for s in steps if s.get("name") == STEP]
    assert "tools/pr_restart.py sweep" in step["run"]
