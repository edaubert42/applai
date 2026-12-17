"""A helper that two test files define alike is defined once, not copied into each new file."""

import ast
from collections import defaultdict
from pathlib import Path

TESTS = Path(__file__).parent
MIN_LINES = 5


def _without_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    first = body[0]
    is_docstring = (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    )
    return body[1:] if is_docstring else body


def duplicated_helpers(root: Path) -> list[str]:
    """One line per body of 5 lines or more that two files under root define, naming both files."""
    seen: dict[str, dict[Path, list[str]]] = defaultdict(lambda: defaultdict(list))
    for path in sorted(root.glob("**/*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if node.name.startswith("test_") or node.end_lineno is None:
                continue
            first_line = min(
                [node.lineno, *(decorator.lineno for decorator in node.decorator_list)]
            )
            if node.end_lineno - first_line + 1 < MIN_LINES:
                continue
            body = "\n".join(ast.dump(statement) for statement in _without_docstring(node.body))
            seen[body][path].append(node.name)
    return [
        "same body in "
        + ", ".join(f"{path.name} ({'/'.join(names)})" for path, names in files.items())
        for files in seen.values()
        if len(files) > 1
    ]


def test_two_files_that_define_a_helper_alike_are_named(tmp_path: Path) -> None:
    helper = '''
import pytest

@pytest.fixture
def engine(tmp_path):
    """The database."""
    first = open_database(tmp_path)
    yield first
    first.dispose()
'''
    (tmp_path / "test_one.py").write_text(helper)
    (tmp_path / "test_two.py").write_text(helper.replace('"""The database."""', "# no docstring"))
    (tmp_path / "test_three.py").write_text(helper.replace("first", "other"))

    found = duplicated_helpers(tmp_path)

    assert len(found) == 1
    assert "test_one.py" in found[0] and "test_two.py" in found[0]
    assert "test_three.py" not in found[0]


def test_a_short_helper_or_a_test_is_not_a_copy(tmp_path: Path) -> None:
    short = "def engine(tmp_path):\n    return open_database(tmp_path)\n"
    long_test = "def test_it(tmp_path):\n    a = 1\n    b = 2\n    c = 3\n    assert a + b + c\n"
    (tmp_path / "test_one.py").write_text(short + long_test)
    (tmp_path / "test_two.py").write_text(short + long_test)

    assert duplicated_helpers(tmp_path) == []


def test_every_helper_of_the_tests_is_defined_once() -> None:
    assert duplicated_helpers(TESTS) == []
