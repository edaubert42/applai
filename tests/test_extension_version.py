"""Tests for tools/extension_version.py: real git repositories in temporary directories."""

import json
import subprocess
from pathlib import Path

import pytest
import yaml
from extension_version import main

CI = Path(__file__).parents[1] / ".github/workflows/ci.yml"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _manifest(version: str) -> str:
    return json.dumps({"manifest_version": 3, "name": "applAI", "version": version}) + "\n"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git repository with extension/manifest.json on main and branch `work` checked out."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "ada@example.org")
    _git(tmp_path, "config", "user.name", "Ada Martin")
    _commit(
        tmp_path,
        {
            "extension/manifest.json": _manifest("0.9.0"),
            "extension/fill.js": "export function fillForm() {}\n",
            "extension/background.test.js": "// tests\n",
            "extension/fill.d.ts": "export function fillForm(): void;\n",
        },
    )
    _git(tmp_path, "checkout", "-q", "-b", "work")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _commit(repo: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "work")


def test_runtime_change_without_or_lower_bump_fails(repo: Path, capsys: pytest.CaptureFixture[str]):
    _commit(repo, {"extension/fill.js": "export function fillForm() { return 1; }\n"})
    assert main(["main"]) == 1
    out = capsys.readouterr().out
    assert "extension/manifest.json" in out and "0.9.0" in out
    _commit(repo, {"extension/manifest.json": _manifest("0.8.9")})
    assert main(["main"]) == 1


def test_runtime_change_with_numeric_version_bump_passes(repo: Path):
    _commit(
        repo, {"extension/fill.js": "return 1;\n", "extension/manifest.json": _manifest("0.10.0")}
    )
    assert main(["main"]) == 0


@pytest.mark.parametrize(
    "path", ["extension/background.test.js", "extension/fill.d.ts", "src/a.py"]
)
def test_non_runtime_changes_pass_without_bump(repo: Path, path: str):
    _commit(repo, {path: "// changed\n"})
    assert main(["main"]) == 0


def test_merge_checkout_checks_only_the_pr_after_main_moved(repo: Path):
    _commit(repo, {"src/pr.py": "x = 1\n"})
    _git(repo, "checkout", "-q", "main")
    _commit(
        repo, {"extension/fill.js": "return 2;\n", "extension/manifest.json": _manifest("0.10.0")}
    )
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "work")
    assert main(["HEAD^1"]) == 0


def test_ci_runs_extension_version_check_on_pull_requests():
    workflow = yaml.safe_load(CI.read_text())
    job = workflow["jobs"]["size"]
    assert "pull_request" in job["if"]
    assert "tools/extension_version.py HEAD^1" in "\n".join(s.get("run", "") for s in job["steps"])
    checks = "\n".join(s.get("run", "") for s in workflow["jobs"]["checks"]["steps"])
    assert "extension_version.py" not in checks
