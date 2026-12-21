"""Fail when a source file, a test file or a folder of modules grows past its cap, or a test file
imports from another test file.

Caps: 500 lines for a source file under src/applai, tools, frontend/src or extension (migrations
excluded); 1,000 lines for a test file (`tests/`, `*.test.*`); 15 modules in a folder of src/applai,
frontend/src or extension (test files, `__init__.py` and `__main__.py` not counted;
`migrations/versions` has no cap).

What is over a cap when this check was built is listed in tools/structure_baseline.txt, one
`path number` per line: a listed path is frozen at its number, and its line goes once the path is
under its cap or gone. Lowering a number never fails.

A file under tests/ that imports from a `test_*.py` module (`from test_x import`, `import test_x`)
fails with its path and line: what tests share lives in `tests/conftest.py`, `tests/helpers.py` or
a module of its domain that is not a test file.

Usage: python3 tools/structure.py [ROOT]   (default: this repository)
"""

import ast
import os
import sys
from pathlib import Path

SOURCE_LINES = 500
TEST_LINES = 1000
FOLDER_MODULES = 15
CODE = {".py", ".js", ".ts", ".tsx"}
FILE_ROOTS = ("src/applai", "tools", "frontend/src", "extension", "tests")
FOLDER_ROOTS = ("src/applai", "frontend/src", "extension")
NO_LINE_CAP = "src/applai/migrations/"
NO_FOLDER_CAP = "src/applai/migrations/versions"
SKIPPED_DIRS = {"node_modules", "__pycache__"}
BASELINE = "tools/structure_baseline.txt"
ADVICE = "split it, or put the new code in a module of its stage"
TEST_IMPORT_ADVICE = "move what it shares to tests/conftest.py, tests/helpers.py or a domain module"


def _is_test(path: str) -> bool:
    return path.startswith("tests/") or ".test." in path.rsplit("/", 1)[-1]


def _code_files(root: Path) -> list[str]:
    found: list[str] = []
    for top in FILE_ROOTS:
        for folder, dirs, names in os.walk(root / top):
            dirs[:] = [d for d in dirs if d not in SKIPPED_DIRS and not d.startswith(".")]
            for name in names:
                if Path(name).suffix in CODE:
                    found.append((Path(folder) / name).relative_to(root).as_posix())
    return sorted(found)


def measure(root: Path) -> dict[str, tuple[int, int, str]]:
    """Each file and folder under a cap: path -> (number, cap, unit)."""
    sizes: dict[str, tuple[int, int, str]] = {}
    modules: dict[str, int] = {}
    for path in _code_files(root):
        test = _is_test(path)
        if not path.startswith(NO_LINE_CAP):
            lines = len((root / path).read_text(encoding="utf-8").splitlines())
            sizes[path] = (lines, TEST_LINES if test else SOURCE_LINES, "lines")
        folder, name = path.rsplit("/", 1)
        counted = not test and name not in {"__init__.py", "__main__.py"}
        if counted and folder.startswith(FOLDER_ROOTS) and not folder.startswith(NO_FOLDER_CAP):
            modules[folder] = modules.get(folder, 0) + 1
    sizes.update({folder: (n, FOLDER_MODULES, "modules") for folder, n in modules.items()})
    return sizes


def listed(root: Path) -> dict[str, int]:
    file = root / BASELINE
    if not file.exists():
        return {}
    lines = [line for line in file.read_text(encoding="utf-8").splitlines() if line.strip()]
    return {path: int(number) for path, number in (line.rsplit(None, 1) for line in lines)}


def problems(root: Path) -> list[str]:
    sizes = measure(root)
    frozen = listed(root)
    found: list[str] = []
    for path, (number, cap, unit) in sorted(sizes.items()):
        if path in frozen and number > cap:
            if number > frozen[path]:
                found.append(
                    f"{path}: {number} {unit}, listed at {frozen[path]} (cap {cap}): "
                    f"a listed path is frozen at its size; {ADVICE}."
                )
        elif number > cap:
            found.append(f"{path}: {number} {unit}, cap {cap}: {ADVICE}.")
    for path, number in sorted(frozen.items()):
        size = sizes.get(path)
        if size is None or size[0] <= size[1]:
            now = "gone" if size is None else f"now {size[0]} {size[2]}, under its cap {size[1]}"
            found.append(f"{path}: listed at {number} but {now}: remove its line from {BASELINE}.")
    return found


def imports_of_tests(root: Path) -> list[str]:
    """Each import of a `test_*` module in a file under tests/: `path:line: message`."""
    found: list[str] = []
    for path in _code_files(root):
        if not path.startswith("tests/") or not path.endswith(".py"):
            continue
        try:
            tree = ast.parse((root / path).read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = [node.module or ""]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            else:
                continue
            found += [
                f"{path}:{node.lineno}: imports from {module}, a test file: {TEST_IMPORT_ADVICE}."
                for module in modules
                if module.split(".")[0].startswith("test_")
            ]
    return found


def main(argv: list[str]) -> int:
    root = Path(argv[0]) if argv else Path(__file__).resolve().parents[1]
    found = problems(root) + imports_of_tests(root)
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
