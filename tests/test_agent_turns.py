"""The turn limit of each agent step in .github/workflows/."""

from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).parents[1] / ".github/workflows"
HARD = "contains(github.event.pull_request.labels.*.name, 'hard')"

LIMITS = {
    ("agent-coder.yml", "code"): ["200", "25"],  # the coder, then the answerer
    ("agent-fixer.yml", "on-mention"): ["60"],
    ("agent-fixer.yml", "on-ci-failure"): ["40"],
    ("agent-fixer.yml", "on-review-verdict"): ["100"],
    ("agent-fixer.yml", "on-conflict"): ["100"],
    ("agent-learner.yml", "learn"): ["25"],
    ("agent-reviewer.yml", "review"): [f"${{{{ {HARD} && 50 || 30 }}}}"],
    ("agent-sweep.yml", "sweep"): ["1"],
}


def test_claude_code_alone_enforces_each_agents_turn_limit():
    """The action compares `--max-turns` with a count of tool results: a finished run fails."""
    limits: dict[tuple[str, str], list[str]] = {}
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for name, job in yaml.safe_load(path.read_text())["jobs"].items():
            for step in job.get("steps", []):
                if "claude-code-action" in step.get("uses", ""):
                    assert "--max-turns" not in step["with"]["claude_args"], f"{path.name}: {name}"
                    limit = str(step.get("env", {}).get("CLAUDE_CODE_MAX_TURNS"))
                    limits.setdefault((path.name, name), []).append(limit)
    assert limits == LIMITS
