"""review_verdict.py: a reviewer run that posted no verdict fails, so the sweep reruns it (#835).

GitHub is faked through `gh` (the network); the execution file is a real one on disk.
"""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from review_verdict import main

REVIEWER = Path(__file__).parents[1] / ".github/workflows/agent-reviewer.yml"
STARTED = "2026-12-15T10:00:00Z"


def _comment(login: str, body: str, at: str) -> dict[str, Any]:
    return {"user": {"login": login}, "body": body, "created_at": at}


def _thread(*comments: dict[str, Any]):
    def run(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        assert args[:4] == ["gh", "api", "--paginate", "--slurp"]
        assert "/issues/12/comments?" in args[4]
        return subprocess.CompletedProcess(args, 0, json.dumps([list(comments)]), "")

    return run


@pytest.fixture
def execution(tmp_path: Path) -> str:
    """The run ended normally after 2 turns, having posted nothing (#829)."""
    path = tmp_path / "execution.json"
    path.write_text(json.dumps([{"type": "result", "is_error": False, "result": "Done."}]))
    return str(path)


EARLIER = _comment("claude[bot]", "Verdict: ready to merge", "2026-12-15T09:58:00Z")
OWNER = _comment("owner-of-applai", "Verdict: ready to merge", "2026-12-15T10:03:00Z")
FIXER = _comment("claude[bot]", "Fixed: the offer keeps its state.", "2026-12-15T10:03:00Z")


@pytest.mark.parametrize("thread", [[], [EARLIER], [OWNER, FIXER]])
def test_a_run_with_no_verdict_of_its_own_fails_and_says_how_the_agent_ended(
    capsys: pytest.CaptureFixture[str], execution: str, thread: list[dict[str, Any]]
):
    assert main(["12", STARTED, execution], run=_thread(*thread)) == 1
    out = capsys.readouterr().out
    assert "no verdict" in out and "Ended: normally." in out


def test_a_run_that_posted_its_verdict_passes(execution: str):
    verdict = _comment("claude[bot]", "Verdict: changes needed\n- x", "2026-12-15T10:04:00Z")
    assert main(["12", STARTED, execution], run=_thread(EARLIER, verdict)) == 0


def test_the_reviewer_checks_its_verdict_last_unless_it_skipped():
    steps = yaml.safe_load(REVIEWER.read_text())["jobs"]["review"]["steps"]
    started = next(i for i, s in enumerate(steps) if s.get("id") == "start")
    review = next(i for i, s in enumerate(steps) if "claude-code-action" in s.get("uses", ""))
    check = steps[-1]
    assert started < review and steps[review]["id"] == "review"
    assert "tools/review_verdict.py" in check["run"]
    assert check["if"] == "${{ !cancelled() && steps.scope.outputs.mode != 'skip' }}"
    assert check["env"]["STARTED"] == "${{ steps.start.outputs.at }}"
    assert check["env"]["EXECUTION_FILE"] == "${{ steps.review.outputs.execution_file }}"
