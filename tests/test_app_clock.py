"""The app clock: code the web app runs reads the time from its caller, never the wall clock.

The test parses the source of src/applai (nothing is imported or mocked), so a call the check
should catch is written to a temporary tree and the real source is checked against the same
allowlist.
"""

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[1] / "src" / "applai"
CLOCK_READS = {"now", "utcnow", "today"}

# Calls that run outside the web app, or define the helper others call: (file, function).
ALLOWED = {
    ("backup.py", "back_up"),
    ("backup.py", "back_up_if_due"),
    ("bench/triage.py", "run_triage_bench"),
    ("watch/details.py", "describe_offer"),
    ("watch/page/content.py", "_closed"),
    ("watch/linkedin.py", "_utc_now"),
    ("watch/mail.py", "read_alerts"),
    ("watch/replies.py", "read_replies"),
    ("models/base.py", "utc_now"),
    ("watch/notion.py", "set_write_status"),
    ("form/validation.py", "write_sent_in_background"),
    ("watch/notion.py", "write_sent"),
    ("offers/retriage.py", "_close"),
    ("watch/scan.py", "local_now"),
    ("trace.py", "utc_now"),
}  # fmt: skip

HOW = (
    "read the app clock instead: the caller passes `utc(request.app.state.clock())` "
    "(applai.models.base), as app.py does, and the function takes the time as a parameter"
)


def _wall_clock_reads(tree: ast.AST) -> Iterator[tuple[int, str]]:
    """The line and enclosing function of each datetime.now, utcnow or today in tree."""

    def walk(node: ast.AST, function: str) -> Iterator[tuple[int, str]]:
        for child in ast.iter_child_nodes(node):
            inner = (
                child.name
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
                else function
            )
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
                owner = child.func.value
                named = owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", "")
                if child.func.attr in CLOCK_READS and named == "datetime":
                    yield child.lineno, function
            yield from walk(child, inner)

    return walk(tree, "")


def wall_clock_calls(source: Path) -> list[str]:
    """One message per call of the wall clock in source outside ALLOWED."""
    found: list[str] = []
    for path in sorted(source.rglob("*.py")):
        name = path.relative_to(source).as_posix()
        for line, function in _wall_clock_reads(ast.parse(path.read_text(encoding="utf-8"))):
            if (name, function) not in ALLOWED:
                found.append(f"{path}:{line}: datetime.now in {function or 'the module'}; {HOW}")
    return found


def _tree(tmp_path: Path, name: str, code: str) -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code, encoding="utf-8")
    return tmp_path


def test_a_new_datetime_now_outside_the_allowlist_fails_with_its_path_and_line(tmp_path: Path):
    source = _tree(tmp_path, "shipping.py", "from datetime import UTC, datetime\n\n\n"
                   "def ship():\n    return datetime.now(UTC)\n")  # fmt: skip

    [message] = wall_clock_calls(source)

    assert message.startswith(f"{source / 'shipping.py'}:5:")
    assert "request.app.state.clock()" in message


@pytest.mark.parametrize("call", ["datetime.now()", "datetime.utcnow()", "datetime.today()",
                                  "datetime.datetime.now()"])  # fmt: skip
def test_every_way_to_read_the_wall_clock_fails(tmp_path: Path, call: str):
    source = _tree(
        tmp_path, "shipping.py", f"import datetime\n\n\ndef ship():\n    return {call}\n"
    )

    assert len(wall_clock_calls(source)) == 1


def test_a_call_in_an_allowlisted_function_passes_and_in_another_function_of_its_file_fails(
    tmp_path: Path,
):
    body = "from datetime import datetime\n\n\ndef {name}():\n    return datetime.now()\n"
    allowed = _tree(tmp_path / "allowed", "trace.py", body.format(name="utc_now"))
    other = _tree(tmp_path / "other", "trace.py", body.format(name="stamp"))

    assert wall_clock_calls(allowed) == []
    [message] = wall_clock_calls(other)
    assert message.startswith(f"{other / 'trace.py'}:5:")


def test_no_wall_clock_read_in_src_applai_is_left_outside_the_allowlist():
    assert wall_clock_calls(SOURCE) == []
