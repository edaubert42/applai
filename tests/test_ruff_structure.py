"""Lint holds the structure: a function-local import, or a function too long, too complex or with
too many arguments, fails `ruff check`; the list of silenced old violations can only shrink.

Real ruff runs on real files; nothing is faked.
"""

import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
CONFIG = ROOT / "pyproject.toml"

LOCAL_IMPORT = "def f():\n    import os\n\n    return os\n"
SIX_ARGUMENTS = "def f(a, b, c, d, e, g):\n    return a\n"
COMPLEX = "def f(x):\n" + "".join(f"    if x == {i}:\n        return {i}\n" for i in range(10))
LONG = "def f():\n" + "    x = 0\n" * 51


def _ruff(*args: str, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--output-format", "json", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def _codes(result: subprocess.CompletedProcess[str]) -> set[str]:
    return {violation["code"] for violation in json.loads(result.stdout)}


@pytest.mark.parametrize(
    ("source", "rule"),
    [
        (LOCAL_IMPORT, "PLC0415"),
        (SIX_ARGUMENTS, "PLR0913"),
        (COMPLEX, "C901"),
        (LONG, "PLR0915"),
    ],
)
def test_the_repository_configuration_fails_a_module_that_breaks_a_structure_rule(
    tmp_path: Path, source: str, rule: str
) -> None:
    module = tmp_path / "module.py"
    module.write_text(source)

    result = _ruff("--config", str(CONFIG), str(module), cwd=tmp_path)

    assert result.returncode == 1
    assert rule in _codes(result)


def test_a_function_with_many_arguments_is_allowed_under_tests(tmp_path: Path) -> None:
    shutil.copy(CONFIG, tmp_path / "pyproject.toml")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_module.py").write_text(SIX_ARGUMENTS)

    result = _ruff("tests", cwd=tmp_path)

    assert "PLR0913" not in _codes(result)


def _useless_entries(ignores: dict[str, list[str]], root: Path) -> list[str]:
    """The `file: rule` entries whose file, checked alone and bare, does not break the rule."""
    useless: list[str] = []
    for pattern, rules in ignores.items():
        if any(character in pattern for character in "*?["):
            continue
        for rule in rules:
            result = _ruff("--isolated", "--select", rule, pattern, cwd=root)
            if not (root / pattern).is_file() or rule not in _codes(result):
                useless.append(f"{pattern}: {rule}")
    return useless


def test_an_ignore_that_silences_nothing_is_reported(tmp_path: Path) -> None:
    (tmp_path / "clean.py").write_text("X = 1\n")
    (tmp_path / "dirty.py").write_text(LOCAL_IMPORT)

    useless = _useless_entries(
        {
            "clean.py": ["PLC0415"],
            "dirty.py": ["PLC0415", "PLR0913"],
            "gone.py": ["C901"],
        },
        tmp_path,
    )

    assert useless == ["clean.py: PLC0415", "dirty.py: PLR0913", "gone.py: C901"]


def test_every_per_file_ignore_still_silences_a_violation() -> None:
    config = tomllib.loads(CONFIG.read_text())
    ignores = config["tool"]["ruff"]["lint"]["per-file-ignores"]

    assert _useless_entries(ignores, ROOT) == []
