"""The fixer after a failed review: who fixes it, with which model, and when the owner takes over.

The steps are read from agent-fixer.yml; the one that counts the verdicts runs in bash as on
GitHub, against a fake `gh` on PATH.
"""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from pr_restart import MAX_REVIEWS

ROOT = Path(__file__).parents[1]
WORKFLOW = ROOT / ".github/workflows/agent-fixer.yml"
FAKE_GH = """#!/bin/sh
case "$*" in
  "pr view"*) echo '{"state": "OPEN", "isCrossRepository": false, "headRefName": "agent/x"}' ;;
  *"/comments --paginate --slurp") cat "$COMMENTS" ;;
  *"/commits --paginate"*) echo 2026-12-01T08:00:00Z ;;
  *) exit 1 ;;
esac
"""


def _steps() -> list[dict[str, Any]]:
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]["on-review-verdict"]["steps"]


def _step(start: str) -> dict[str, Any]:
    return next(s for s in _steps() if s.get("name", "").startswith(start))


def _agent() -> dict[str, str]:
    return next(s["with"] for s in _steps() if "claude-code-action" in s.get("uses", ""))


def _verdicts(tmp_path: Path, failed: int, event: str) -> dict[str, str]:
    """The outputs of the counting step on an agent PR with that many failed reviews."""
    (tmp_path / "gh").write_text(FAKE_GH)
    (tmp_path / "gh").chmod(0o755)
    thread = [
        {
            "user": {"login": "claude[bot]"},
            "body": "Verdict: changes needed\n- `watch.py` drops an offer.",
            "created_at": f"2026-12-01T{9 + n:02}:00:00Z",
        }
        for n in range(failed)
    ]
    (tmp_path / "comments.json").write_text(json.dumps([thread]))
    output = tmp_path / "output"
    output.write_text("")
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "COMMENTS": str(tmp_path / "comments.json"),
        "GITHUB_OUTPUT": str(output),
        "REPO": "owner/repo",
        "EVENT": event,
        "PR": "7",
    }
    subprocess.run(["bash", "-e", "-c", _step("Count")["run"]], env=env, check=True)
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


def _value(expression: str, event: str, outputs: dict[str, str]) -> Any:
    """A GitHub expression of these steps, read as Python: `&&` and `||` pick values alike."""
    text = expression.replace("&&", "and").replace("||", "or")
    text = text.replace("steps.verdicts.outputs.count", outputs["count"])
    text = text.replace("steps.verdicts.outputs.go", repr(outputs["go"]))
    return eval(text.replace("github.event_name", repr(event)))


def _option(name: str, event: str, outputs: dict[str, str]) -> str:
    line = next(x for x in _agent()["claude_args"].splitlines() if x.startswith(f"--{name} "))
    return _value(line.split("${{", 1)[1].rsplit("}}", 1)[0].strip(), event, outputs)


@pytest.mark.parametrize("event", ["issue_comment", "workflow_dispatch"])
@pytest.mark.parametrize("failed", [1, 2, 3, 4, 5, 6, 7])
def test_opus_fixes_from_the_second_failed_review_and_the_owner_takes_over_at_the_sixth(
    tmp_path: Path, failed: int, event: str
):
    outputs = _verdicts(tmp_path, failed, event)
    assert (outputs["count"], outputs["go"]) == (str(failed), "true" if failed < 6 else "false")
    if failed < 6:
        opus = failed >= 2
        assert _option("model", event, outputs) == (
            "claude-opus-5-6" if opus else "claude-sonnet-5-6"
        )
        assert _option("effort", event, outputs) == ("high" if opus else "medium")
        assert _value(_step("Second failed review")["if"], event, outputs) is opus
    # A sweep's dispatch follows no new verdict: the owner was told already.
    handed_over = _value(_step("Sixth failed review")["if"], event, outputs)
    assert handed_over is (failed >= 6 and event == "issue_comment")


def test_the_sweep_stops_at_the_same_review_as_the_fixer(tmp_path: Path):
    for failed, go in ((MAX_REVIEWS - 1, "true"), (MAX_REVIEWS, "false")):
        assert _verdicts(tmp_path, failed, "workflow_dispatch")["go"] == go


def test_from_the_third_failed_review_the_fixer_looks_for_the_shared_cause():
    prompt = _agent()["prompt"]
    assert "steps.verdicts.outputs.count >= 3 && " in prompt
    assert "read every earlier verdict" in prompt and "shared cause" in prompt


def test_claude_md_gives_the_same_number():
    text = (ROOT / "CLAUDE.md").read_text()
    assert "after a sixth, the agents stop and hand over to the owner" in text
    assert "2nd to 5th: Opus 5.6, high" in text
