from pathlib import Path

import pytest
from structure import main

ROOT = Path(__file__).parents[1]
ADVICE = "split it, or put the new code in a module of its stage"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """An empty repository: structure.py reads the four source roots and tests/ under it."""
    (tmp_path / "tools").mkdir()
    return tmp_path


def _write(tree: Path, path: str, lines: int) -> None:
    file = tree / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("".join(f"line {i}\n" for i in range(lines)))


def _baseline(tree: Path, *entries: str) -> None:
    (tree / "tools" / "structure_baseline.txt").write_text("".join(f"{e}\n" for e in entries))


def _run(tree: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = main([str(tree)])
    return code, capsys.readouterr().out


@pytest.mark.parametrize(
    "path",
    [
        "src/applai/watch/scan.py",
        "tools/digest.py",
        "frontend/src/review/ReviewScreen.tsx",
        "extension/background.js",
    ],
)
def test_a_source_file_over_500_lines_fails_and_names_the_path_the_number_and_the_cap(
    tree: Path, capsys: pytest.CaptureFixture[str], path: str
):
    _write(tree, path, 500)
    assert _run(tree, capsys)[0] == 0

    _write(tree, path, 501)
    code, out = _run(tree, capsys)

    assert code == 1
    assert path in out
    assert "501" in out
    assert "500" in out
    assert ADVICE in out


def test_a_test_file_has_a_cap_of_1000_lines(tree: Path, capsys: pytest.CaptureFixture[str]):
    for path in ("tests/test_scan.py", "frontend/src/review/ReviewScreen.test.tsx"):
        _write(tree, path, 1000)
    _write(tree, "extension/background.test.js", 1000)
    assert _run(tree, capsys)[0] == 0

    _write(tree, "tests/test_scan.py", 1001)
    _write(tree, "extension/background.test.js", 1001)
    code, out = _run(tree, capsys)

    assert code == 1
    assert "tests/test_scan.py" in out
    assert "extension/background.test.js" in out
    assert "ReviewScreen.test.tsx" not in out
    assert "1001" in out
    assert "1000" in out
    assert ADVICE in out


def test_migrations_and_data_files_have_no_line_cap(tree: Path, capsys: pytest.CaptureFixture[str]):
    _write(tree, "src/applai/migrations/versions/0001_start.py", 900)
    _write(tree, "src/applai/geo/communes.csv", 1200)
    _write(tree, "frontend/src/locales/fr.json", 900)

    assert _run(tree, capsys)[0] == 0


def test_a_folder_of_more_than_15_modules_fails_and_names_the_path_the_number_and_the_cap(
    tree: Path, capsys: pytest.CaptureFixture[str]
):
    for i in range(15):
        _write(tree, f"src/applai/watch/module_{i}.py", 3)
    assert _run(tree, capsys)[0] == 0

    _write(tree, "src/applai/watch/module_15.py", 3)
    code, out = _run(tree, capsys)

    assert code == 1
    assert "src/applai/watch" in out
    assert "16" in out
    assert "15" in out
    assert ADVICE in out


@pytest.mark.parametrize("root", ["src/applai/watch", "frontend/src/review", "extension"])
def test_the_folder_cap_applies_under_each_source_root(
    tree: Path, capsys: pytest.CaptureFixture[str], root: str
):
    for i in range(16):
        _write(tree, f"{root}/module_{i}.ts", 3)

    code, out = _run(tree, capsys)

    assert code == 1
    assert root in out


def test_test_files_and_init_and_main_are_not_counted_in_a_folder(
    tree: Path, capsys: pytest.CaptureFixture[str]
):
    for i in range(15):
        _write(tree, f"frontend/src/review/Module{i}.tsx", 3)
    _write(tree, "frontend/src/review/Module0.test.tsx", 3)
    _write(tree, "frontend/src/review/__init__.py", 1)
    _write(tree, "frontend/src/review/__main__.py", 1)

    assert _run(tree, capsys)[0] == 0


def test_migrations_versions_tools_and_tests_have_no_folder_cap(
    tree: Path, capsys: pytest.CaptureFixture[str]
):
    for i in range(20):
        _write(tree, f"src/applai/migrations/versions/{i:04d}_step.py", 3)
        _write(tree, f"tools/check_{i}.py", 3)
        _write(tree, f"tests/test_{i}.py", 3)

    assert _run(tree, capsys)[0] == 0


def test_a_listed_file_over_the_cap_passes_at_its_listed_size(
    tree: Path, capsys: pytest.CaptureFixture[str]
):
    _write(tree, "src/applai/form/browser.py", 700)
    _baseline(tree, "src/applai/form/browser.py 700")

    assert _run(tree, capsys)[0] == 0


def test_a_listed_file_over_its_listed_number_fails_and_names_both_numbers(
    tree: Path, capsys: pytest.CaptureFixture[str]
):
    _write(tree, "src/applai/form/browser.py", 701)
    _baseline(tree, "src/applai/form/browser.py 700")

    code, out = _run(tree, capsys)

    assert code == 1
    assert "src/applai/form/browser.py" in out
    assert "701" in out
    assert "700" in out
    assert "frozen" in out
    assert ADVICE in out


def test_a_listed_folder_is_frozen_at_its_module_count(
    tree: Path, capsys: pytest.CaptureFixture[str]
):
    for i in range(17):
        _write(tree, f"src/applai/watch/module_{i}.py", 3)
    _baseline(tree, "src/applai/watch 17")
    assert _run(tree, capsys)[0] == 0

    _write(tree, "src/applai/watch/module_17.py", 3)
    code, out = _run(tree, capsys)

    assert code == 1
    assert "src/applai/watch" in out
    assert "18" in out
    assert "17" in out


def test_a_listed_file_now_under_its_cap_fails_until_its_line_is_removed(
    tree: Path, capsys: pytest.CaptureFixture[str]
):
    _write(tree, "src/applai/form/browser.py", 500)
    _baseline(tree, "src/applai/form/browser.py 700")

    code, out = _run(tree, capsys)

    assert code == 1
    assert "src/applai/form/browser.py" in out
    assert "remove" in out

    _baseline(tree)
    assert _run(tree, capsys)[0] == 0


def test_a_listed_path_that_is_gone_fails_until_its_line_is_removed(
    tree: Path, capsys: pytest.CaptureFixture[str]
):
    _baseline(tree, "src/applai/form/browser.py 700")

    code, out = _run(tree, capsys)

    assert code == 1
    assert "src/applai/form/browser.py" in out
    assert "remove" in out


def test_lowering_a_listed_number_never_fails(tree: Path, capsys: pytest.CaptureFixture[str]):
    _write(tree, "src/applai/form/browser.py", 600)
    _baseline(tree, "src/applai/form/browser.py 700")

    assert _run(tree, capsys)[0] == 0


@pytest.mark.parametrize("statement", ["from test_scan import SCAN", "import test_scan as ts"])
def test_a_test_file_importing_from_another_test_file_fails_and_names_the_file_and_the_line(
    tree: Path, capsys: pytest.CaptureFixture[str], statement: str
):
    _write(tree, "tests/test_scan.py", 3)
    (tree / "tests" / "test_mail.py").write_text(f"import json\n{statement}\n")

    code, out = _run(tree, capsys)

    assert code == 1
    assert "tests/test_mail.py:2" in out
    assert "test_scan" in out
    assert "test_scan.py:" not in out


def test_a_test_file_importing_from_a_helper_module_passes(
    tree: Path, capsys: pytest.CaptureFixture[str]
):
    _write(tree, "tests/scan_setup.py", 3)
    (tree / "tests" / "test_mail.py").write_text("from scan_setup import SCAN\nimport json\n")

    assert _run(tree, capsys) == (0, "")


def test_the_repository_passes():
    assert main([str(ROOT)]) == 0


def test_the_readme_names_the_check():
    line = next(
        line for line in (ROOT / "README.md").read_text().splitlines() if "├── tools/" in line
    )
    assert "structure" in line
