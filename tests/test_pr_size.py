import subprocess
from pathlib import Path

import pr_size
import pytest
import yaml
from helpers import git
from pr_size import CODE_LIMIT, TEST_LIMIT, main

CI = Path(__file__).parents[1] / ".github/workflows/ci.yml"
SKIP = "# fmt: " + "skip"  # Split so that this file has no such line of its own.
ROOT = Path(__file__).parents[1]


def _commit(repo: Path, files: dict[str, int | str]) -> None:
    """Write each file (a line count, or its text) and commit them."""
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, int):
            content = "".join(f"line {i}\n" for i in range(content))
        path.write_text(content)
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "work")


def test_code_and_tests_each_have_their_own_limit(repo: Path):
    _commit(repo, {"src/a.py": CODE_LIMIT, "tests/test_a.py": TEST_LIMIT})
    assert main(["main"]) == 0
    _commit(repo, {"src/b.py": 1})
    assert main(["main"]) == 1


def test_tests_over_their_limit_fail_while_code_is_small(repo: Path):
    _commit(repo, {"src/a.py": 10, "tests/test_a.py": TEST_LIMIT + 1})
    assert main(["main"]) == 1


def test_test_files_are_those_under_tests_or_named_dot_test(repo: Path):
    """Together they would exceed the code limit, so each must count as tests."""
    _commit(
        repo,
        {
            "tests/test_a.py": 100,
            "frontend/tests/a.ts": 100,
            "frontend/src/b.test.ts": 100,
        },
    )
    assert main(["main"]) == 0


def test_lock_files_are_not_counted(repo: Path):
    _commit(repo, {"src/a.py": CODE_LIMIT, "uv.lock": 900, "frontend/package-lock.json": 900})
    assert main(["main"]) == 0


def test_failure_prints_both_counts_and_both_limits(repo: Path, capsys: pytest.CaptureFixture[str]):
    _commit(repo, {"src/a.py": 250, "tests/test_a.py": 120})
    assert main(["main"]) == 1
    out = capsys.readouterr().out
    assert f"code 250 changed lines, limit {CODE_LIMIT}" in out
    assert f"tests 120 changed lines, limit {TEST_LIMIT}" in out


def test_a_merge_checkout_counts_only_the_pr_after_main_moved(repo: Path):
    """GitHub checks out the PR merged into today's main; the event's base sha stays old."""
    stale = subprocess.run(
        ["git", "rev-parse", "main"], check=True, capture_output=True, text=True
    ).stdout.strip()
    _commit(repo, {"src/pr.py": 100})
    git(repo, "checkout", "-q", "main")
    _commit(repo, {"src/merged_since.py": 600})
    git(repo, "merge", "-q", "--no-ff", "-m", "merge", "work")
    assert main([stale]) == 1
    assert main(["HEAD^1"]) == 0


def test_a_new_fmt_skip_line_fails_and_names_its_file(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    _commit(repo, {"src/old.py": f"x = 1  {SKIP}\n"})
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "work")
    git(repo, "checkout", "-q", "-b", "next")
    _commit(repo, {"src/old.py": f"x = 1  {SKIP}\ny = 2  {SKIP}\n", "src/ok.py": "z = 3\n"})
    assert main(["main"]) == 1
    out = capsys.readouterr().out
    assert "src/old.py" in out
    assert "src/ok.py" not in out


def test_moving_or_removing_a_fmt_skip_line_never_fails(repo: Path):
    _commit(repo, {"src/a.py": f"x = 1  {SKIP}\n", "src/c.py": f"w = 4  {SKIP}\n"})
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "work")
    git(repo, "checkout", "-q", "-b", "next")
    _commit(repo, {"src/a.py": "x = 1\n", "src/b.py": f"x = 1  {SKIP}\n", "src/c.py": "w = 4\n"})
    assert main(["main"]) == 0


def test_a_fmt_skip_mentioned_mid_line_is_not_counted(repo: Path):
    _commit(repo, {"docs/a.md": f"Never write `{SKIP}` here, it hides lines.\n"})
    assert main(["main"]) == 0


def test_ci_runs_the_check_on_pull_requests_unless_labeled_big_ok():
    workflow = yaml.safe_load(CI.read_text())
    job = workflow["jobs"]["size"]
    assert "pull_request" in job["if"]
    run = "\n".join(step.get("run", "") for step in job["steps"])
    assert "tools/pr_size.py HEAD^1" in run
    assert "big-ok" in run


@pytest.mark.parametrize("doc", ["CLAUDE.md", "README.md", "docs/plan.md"])
def test_the_docs_quote_both_limits(doc: str):
    text = (ROOT / doc).read_text()
    assert f"{CODE_LIMIT} lines of code" in text
    assert f"{TEST_LIMIT} lines of tests" in text


def _block(name: str, count: int, indent: str = "") -> str:
    return "".join(f"{indent}{name}_{i} = {i}\n" for i in range(count))


def _start_from(repo: Path, files: dict[str, int | str]) -> None:
    """Put the files on main, then go back to the branch `work`, merged with it."""
    git(repo, "checkout", "-q", "main")
    _commit(repo, files)
    git(repo, "checkout", "-q", "work")
    git(repo, "merge", "-q", "main")


def test_lines_moved_unchanged_to_another_file_are_not_counted(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    _start_from(repo, {"src/old.py": _block("moved", 300), "src/use.py": "import a\n"})
    imports = "".join(f"import m{i}\n" for i in range(20))
    _commit(repo, {"src/old.py": "", "src/new.py": _block("moved", 300), "src/use.py": imports})
    assert main(["main"]) == 0
    _commit(repo, {"src/extra.py": _block("extra", 200)})
    assert main(["main"]) == 1
    assert "code 221 changed lines" in capsys.readouterr().out


def test_the_count_printed_leaves_out_the_moved_lines(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    _start_from(repo, {"src/old.py": _block("moved", 300)})
    _commit(
        repo, {"src/old.py": "", "src/new.py": _block("moved", 300), "src/e.py": _block("e", 250)}
    )
    assert main(["main"]) == 1
    assert "code 250 changed lines" in capsys.readouterr().out


def test_different_lines_are_not_matched(repo: Path):
    _start_from(repo, {"src/old.py": _block("old", 150)})
    _commit(repo, {"src/old.py": _block("new", 150)})
    assert main(["main"]) == 1


def test_changed_lines_of_a_moved_block_count(repo: Path, capsys: pytest.CaptureFixture[str]):
    _start_from(repo, {"src/old.py": _block("moved", 300)})
    _commit(repo, {"src/old.py": "", "src/new.py": _block("moved", 90) + _block("edited", 210)})
    assert main(["main"]) == 1
    assert "code 420 changed lines" in capsys.readouterr().out


def test_blank_and_punctuation_only_lines_count_even_when_moved(repo: Path):
    filler = "".join(f"{')' if i % 2 else '},'}\n\n" for i in range(150))
    _start_from(repo, {"src/old.py": filler})
    _commit(repo, {"src/old.py": "", "src/new.py": filler})
    assert main(["main"]) == 1


def test_a_line_moved_between_code_and_tests_counts_on_both_sides(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    _start_from(repo, {"src/old.py": _block("moved", 201)})
    _commit(repo, {"src/old.py": "", "tests/test_new.py": _block("moved", 201)})
    assert main(["main"]) == 1
    assert "code 201 changed lines" in capsys.readouterr().out


def test_indentation_does_not_matter_for_a_moved_block(repo: Path):
    _start_from(repo, {"src/old.py": _block("moved", 300)})
    _commit(repo, {"src/old.py": "", "src/new.py": "class A:\n" + _block("moved", 300, "    ")})
    assert main(["main"]) == 0


def test_a_line_moved_inside_one_file_is_still_counted(repo: Path):
    lines = _block("x", 150).splitlines(keepends=True)
    _start_from(repo, {"src/a.py": "".join(lines)})
    _commit(repo, {"src/a.py": "".join(reversed(lines))})
    assert main(["main"]) == 1


def test_the_docstring_and_the_failure_message_say_moved_lines_are_not_counted(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    assert "moved" in (pr_size.__doc__ or "")
    _commit(repo, {"src/a.py": 250})
    main(["main"])
    assert "moved" in capsys.readouterr().out
