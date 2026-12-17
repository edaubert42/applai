"""The stages import each other in one direction only: import-linter checks the layers contract of
`pyproject.toml`, and the list of ignored imports can only shrink.

The real tool runs on the real package; nothing is faked.
"""

import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
CONFIG = ROOT / "pyproject.toml"
LINT_IMPORTS = Path(sys.executable).parent / "lint-imports"


def _lint(config: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(LINT_IMPORTS), "--no-cache", "--no-logo", str(config)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _ignored_imports() -> list[str]:
    config = tomllib.loads(CONFIG.read_text())
    return config["tool"]["importlinter"]["contracts"][0]["ignored_imports"]


def _config_with(tmp_path: Path, ignored: list[str]) -> Path:
    """A copy of the repository's configuration whose ignored imports are `ignored`."""
    text = CONFIG.read_text()
    block = re.search(r"^ignored_imports = \[.*?^\]\n", text, re.DOTALL | re.MULTILINE)
    assert block
    lines = "".join(f'    "{line}",\n' for line in ignored)
    config = tmp_path / "pyproject.toml"
    config.write_text(text.replace(block.group(0), f"ignored_imports = [\n{lines}]\n"))
    return config


def test_the_contract_is_kept_on_the_repository() -> None:
    result = _lint(CONFIG)

    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    "line",
    [
        "applai.form.review_form -> applai.apply.fast_apply",  # inside a function only
        "applai.form.browser -> applai.apply.fast_apply",  # at the top of a module
    ],
)
def test_an_import_against_the_order_that_is_not_ignored_fails_and_is_named(
    tmp_path: Path, line: str
) -> None:
    ignored = _ignored_imports()
    assert line in ignored

    result = _lint(_config_with(tmp_path, [other for other in ignored if other != line]))

    assert result.returncode != 0
    assert line in result.stdout


def test_chrome_is_a_layer_between_texts_and_offers_reached_by_no_ignored_import() -> None:
    config = tomllib.loads(CONFIG.read_text())
    layers = config["tool"]["importlinter"]["contracts"][0]["layers"]

    assert layers.index("applai.chrome") == layers.index("applai.texts") + 1
    assert layers.index("applai.offers") == layers.index("applai.chrome") + 1
    assert not [line for line in _ignored_imports() if "chrome" in line]
    assert _lint(CONFIG).returncode == 0


def test_an_ignored_import_that_does_not_exist_fails(tmp_path: Path) -> None:
    ghost = "applai.watch.scan -> applai.offers.nowhere"

    result = _lint(_config_with(tmp_path, [*_ignored_imports(), ghost]))

    assert result.returncode != 0
    assert "nowhere" in result.stdout


def test_no_module_of_watch_imports_a_stage_above_it() -> None:
    watch = ROOT / "src" / "applai" / "watch"
    imported = {
        f"{path.name}: {node.module}"
        for path in watch.glob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("applai.offers")
    }

    assert not imported
    assert not [line for line in _ignored_imports() if line.startswith("applai.watch.")]
