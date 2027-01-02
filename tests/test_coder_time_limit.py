"""A coder cut at its time limit says so on its issue (#1600); tests/test_questions.py restarts it.

The stop step runs in bash as on GitHub, with a fake `gh` (the network) that answers its two
questions and keeps the comment it posts.
"""

import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).parents[1]
JOB: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows/agent-coder.yml").read_text())[
    "jobs"
]["code"]
CODER = next(s for s in JOB["steps"] if s.get("id") == "coder")
SAY_SO = next(s for s in JOB["steps"] if "without a PR or questions" in s.get("name", ""))
CUT = "Ended: at the time limit."
LIMIT: int = CODER["timeout-minutes"]
GH = """#!/bin/sh
case "$1 $2" in
  "pr list") echo "$PR" ;;
  "issue view") echo "$SAID" ;;
  "issue comment") cp "$5" "$RUNNER_TEMP/posted.md" ;;
esac
"""


def _stop_comment(
    tmp_path: Path, minutes: int, pr: bool = False, said: bool = False, result: str = ""
) -> str | None:
    """What the stop step posts for a coder started minutes ago, None when it posts nothing."""
    (tmp_path / "gh").write_text(GH)
    (tmp_path / "gh").chmod(0o755)
    (tmp_path / "result.json").write_text(result)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "ISSUE": "40",
        "RUN": "https://github.com/example/runs/1",
        "STARTED": (datetime.now(UTC) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "LIMIT": str(SAY_SO["env"].get("LIMIT")),
        "EXECUTION_FILE": str(tmp_path / "result.json") if result else "",
        "PR": str(pr).lower(),
        "SAID": str(said).lower(),
    }
    subprocess.run(["bash", "-e", "-c", SAY_SO["run"]], cwd=ROOT, env=env, check=True)
    posted = tmp_path / "posted.md"
    return posted.read_text() if posted.exists() else None


def test_the_coder_is_cut_before_its_job_which_keeps_time_to_say_so():
    """GitHub cancels a job at its limit, and every step with it; a step at its own only fails."""
    assert JOB["timeout-minutes"] >= LIMIT + 10
    assert SAY_SO["env"]["LIMIT"] == LIMIT
    assert SAY_SO["if"].startswith("${{ !cancelled()")  # a run cancelled by hand stays silent


def test_a_coder_cut_at_its_limit_says_so_on_its_issue(tmp_path: Path):
    posted = _stop_comment(tmp_path, minutes=LIMIT + 1)
    assert posted and posted.startswith("Coder: stopped without a PR or questions (https://")
    assert CUT in posted.splitlines() and "on an error" not in posted


def test_a_coder_cut_after_its_pr_or_its_questions_says_nothing(tmp_path: Path):
    assert _stop_comment(tmp_path, minutes=LIMIT + 1, pr=True) is None
    assert _stop_comment(tmp_path, minutes=LIMIT + 1, said=True) is None


@pytest.mark.parametrize(
    ("minutes", "result", "ended"),
    [
        (LIMIT - 1, "", "Ended: on an error."),  # the API failed before the first answer
        (LIMIT + 1, '[{"type": "result", "is_error": true}]', "Ended: on an error."),
        (LIMIT + 1, '[{"type": "result", "is_error": false}]', "Ended: normally."),
    ],
)
def test_a_coder_that_ended_by_itself_is_not_said_cut(
    tmp_path: Path, minutes: int, result: str, ended: str
):
    posted = _stop_comment(tmp_path, minutes, result=result)
    assert posted and ended in posted.splitlines() and CUT not in posted
