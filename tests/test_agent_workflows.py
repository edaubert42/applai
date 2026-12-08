"""Tests for tools/agent_workflows.py: real git repositories in temporary directories."""

import subprocess
from pathlib import Path

import pytest
import yaml
from agent_workflows import main

CI = Path(__file__).parents[1] / ".github/workflows/ci.yml"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _commit(repo: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "work")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git repository with a workflow on main and branch `work` checked out."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "ada@example.org")
    _git(tmp_path, "config", "user.name", "Ada Martin")
    _commit(tmp_path, {".github/workflows/ci.yml": "name: CI\n", "src/a.py": "x = 1\n"})
    _git(tmp_path, "checkout", "-q", "-b", "work")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_agent_branch_changing_a_workflow_fails_naming_the_file(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    _commit(repo, {".github/workflows/ci.yml": "name: CI\non: push\n", "src/a.py": "x = 2\n"})
    assert main(["agent/issue-12", "main"]) == 1
    out = capsys.readouterr().out
    assert ".github/workflows/ci.yml" in out and "src/a.py" not in out


def test_agent_branch_changing_no_workflow_passes(repo: Path):
    _commit(repo, {"src/a.py": "x = 2\n", ".github/pull_request_template.md": "## Why\n"})
    assert main(["agent/issue-12", "main"]) == 0


def test_owner_branch_may_change_workflows(repo: Path):
    _commit(repo, {".github/workflows/ci.yml": "name: CI\non: push\n"})
    assert main(["ci/new-check", "main"]) == 0


def test_ci_runs_the_check_on_pull_requests_with_the_head_branch():
    job = yaml.safe_load(CI.read_text())["jobs"]["size"]
    assert "pull_request" in job["if"]
    step = next(s for s in job["steps"] if "tools/agent_workflows.py" in s.get("run", ""))
    assert step["env"]["HEAD_REF"] == "${{ github.head_ref }}"
    assert '"$HEAD_REF" HEAD^1' in step["run"]
