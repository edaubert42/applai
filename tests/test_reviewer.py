"""The reviewer's rules, read from its workflow: they decide what the fixer fixes."""

from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]
WORKFLOW = ROOT / ".github/workflows/agent-reviewer.yml"


def _prompt() -> str:
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = [step for job in workflow["jobs"].values() for step in job["steps"]]
    return next(step["with"]["prompt"] for step in steps if "prompt" in step.get("with", {}))


def test_a_bug_blocks_even_when_rare_so_the_fixer_fixes_it():
    prompt = " ".join(_prompt().split())
    assert "A bug blocks, even a rare one" in prompt
    only_minor = "`non-blocking` is only for naming, style, or a missing test of code that works"
    assert only_minor in prompt


def test_a_line_the_issue_does_not_ask_for_blocks_but_the_size_alone_does_not():
    """The size check only warns up to its ceiling (ADR 0029)."""
    step1 = _prompt().split("1. Spec:", 1)[1].split("\n", 1)[0]
    assert "a line the issue does not ask for blocks" in step1
    assert "the size of the PR alone is no finding" in step1


def test_an_adr_that_says_more_than_its_issue_blocks_as_no_one_may_read_it_after():
    prompt = " ".join(_prompt().split())
    step3 = prompt.split("3. Rules of CLAUDE.md", 1)[1].split("4. Bugs", 1)[0]
    assert "an ADR the PR adds, changes or removes" in step3
    assert "anything its issue did not decide blocks" in step3


def test_claude_md_gives_the_same_rule():
    assert "A bug blocks, even a rare one" in (ROOT / "CLAUDE.md").read_text()


def test_reviewer_prompt_checks_target_against_after_only_when_issue_has_target():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = workflow["jobs"]["review"]["steps"]
    target_step = next(s for s in steps if s.get("id") == "target")
    assert target_step["if"] == "steps.scope.outputs.mode != 'skip'"
    assert "tools/review_target.py" in target_step["run"]

    prompt = _prompt()
    assert "steps.target.outputs.has_target == 'true'" in prompt
    assert "target.png" in prompt and "after.png" in prompt
    assert "|| ''" in prompt  # says nothing about target/After when issue has no ## Target
    # Target check belongs to step 1 (Spec).
    step1 = prompt.split("1. Spec:", 1)[1].split("\n", 1)[0]
    assert "steps.target.outputs.has_target == 'true'" in step1
    assert "layout, elements and states" in step1
    assert "blocks the merge" in step1


def test_claude_md_documents_target_image_steps_in_at_most_four_lines():
    text = (ROOT / "CLAUDE.md").read_text()
    section = text.split("## Agents that build applAI", 1)[1]
    blocks = [b.strip() for b in section.split("\n\n") if "tools/screenshot.py --html" in b]
    assert len(blocks) == 1
    lines = [line for line in blocks[0].splitlines() if line.strip()]
    assert len(lines) <= 4
    joined = " ".join(lines)
    assert "HTML" in joined
    assert "screenshots" in joined
    assert "issue-<n>/target.png" in joined
    assert "## Target" in joined


def test_answerer_can_draw_and_attach_a_target_image_when_coder_asks():
    coder_wf = yaml.safe_load((ROOT / ".github/workflows/agent-coder.yml").read_text())
    agents = [
        s for s in coder_wf["jobs"]["code"]["steps"] if "claude-code-action" in s.get("uses", "")
    ]
    answerer = agents[1]["with"]
    assert "tools/screenshot.py" in answerer["claude_args"]
    assert "## Target" in answerer["prompt"] and "tools/screenshot.py" in answerer["prompt"]


def _claude_args() -> str:
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["review"]["steps"]
    return next(s["with"]["claude_args"] for s in steps if "claude_args" in s.get("with", {}))


def test_a_hard_pr_gets_50_turns_and_a_normal_one_30():
    hard = "contains(github.event.pull_request.labels.*.name, 'hard')"
    assert f"--max-turns ${{{{ {hard} && 50 || 30 }}}}" in _claude_args()


def test_the_reviewer_may_read_git_diffs_and_commits():
    allowed = _claude_args().split('--allowedTools "', 1)[1].split('"', 1)[0].split(",")
    assert "Bash(git diff:*)" in allowed and "Bash(git show:*)" in allowed
