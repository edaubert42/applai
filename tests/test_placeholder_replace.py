"""A value put in a message placeholder is shown exactly as written. `String.replace` reads `$&`,
`$'` and `$$` in a replacement string, so only a function or a string literal may be one."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent

NAME = r"(?:[A-Za-z_]\w*|\$\{[^}\n]*\}|\(\\w\+\)|\\w\+)"
# A string or a regex that holds a `{name}` placeholder; `${x}` in a template is not one.
PLACEHOLDER = (
    rf""""[^"\n]*(?<!\$)\{{{NAME}\}}[^"\n]*"|'[^'\n]*(?<!\$)\{{{NAME}\}}[^'\n]*'"""
    rf"|`[^`\n]*(?<!\$)\{{{NAME}\}}[^`\n]*`"
    rf"|/(?:[^/\n\\]|\\.)*?\\?\{{{NAME}\\?\}}(?:[^/\n\\]|\\.)*/[a-z]*"
)
FUNCTION = (
    r"(?:async\s+)?(?:function\b|[A-Za-z_$][\w$]*\s*=>"
    r"|\((?:[^()]|\([^()]*\))*\)\s*(?::[^=;\n]*)?=>)"
)
# The whole argument: `"a" + b` and a template with `${}` are not literals.
LITERAL = (
    r"""(?:"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\$]|\\.|\$(?!\{))*`)\s*,?\s*\)"""
)
LEAK = re.compile(
    rf"\.replace(?:All)?\(\s*(?:{PLACEHOLDER})\s*,(?!\s*(?:{FUNCTION}|{LITERAL}))",
)


def sources(root: Path) -> Iterator[Path]:
    for folder in (root / "extension", root / "frontend" / "src"):
        for path in sorted(folder.rglob("*")):
            test = ".test." in path.name or "tests" in path.relative_to(folder).parts
            if path.suffix in {".js", ".ts", ".tsx"} and not test:
                yield path


def leaks(root: Path) -> list[str]:
    """`file:line` of each placeholder filled with what `String.replace` may alter."""
    found: list[str] = []
    for path in sources(root):
        text = path.read_text()
        for call in LEAK.finditer(text):
            line = text.count("\n", 0, call.start()) + 1
            found.append(f"{path.relative_to(root).as_posix()}:{line}")
    return found


def written(root: Path, name: str, code: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code)
    return root


def test_no_source_passes_a_value_to_replace_as_a_replacement_string():
    assert ROOT / "frontend/src/shared/lib/server-message.ts" in set(sources(ROOT))
    assert ROOT / "extension/popup.js" in set(sources(ROOT))
    assert leaks(ROOT) == []


@pytest.mark.parametrize(
    "call",
    [
        'message.replace("{detail}", detail)',
        "message.replaceAll('{reason}', reason)",
        "message.replace(`{n}`, String(n))",
        "message.replace(`{${key}}`, value)",
        r"message.replace(/\{detail\}/g, detail)",
        'message.replace(\n  "{detail}",\n  (detail ?? ""),\n)',
        'message.replace("{detail}", "a " + detail)',
        'message.replace("{detail}", `a ${detail}`)',
    ],
)
def test_a_value_passed_as_the_replacement_is_named_with_its_file_and_line(
    tmp_path: Path, call: str
):
    root = written(tmp_path, "extension/panel/words.js", f"\nconst said = {call};\n")

    assert leaks(root) == ["extension/panel/words.js:2"]


@pytest.mark.parametrize(
    "call",
    [
        'message.replace("{detail}", () => detail)',
        'message.replace("{detail}", "les quais")',
        "message.replace('{detail}', 'a $& b',)",
        "message.replace(\n  `{detail}`,\n  `les quais`\n)",
        r"message.replace(/\{(\w+)\}/g, (_, name: string) => String(values[name]))",
        'message.replaceAll("{n}", function () { return n; })',
        'message.replace("{n}", async value => value)',
        'url.replace(`${base}/`, path) + text.replace(/a{2}/g, " ")',
    ],
)
def test_a_function_or_a_string_literal_replacement_passes(tmp_path: Path, call: str):
    root = written(tmp_path, "frontend/src/words.ts", f"const said = {call};\n")

    assert leaks(root) == []


@pytest.mark.parametrize(
    "name",
    ["extension/panel/words.test.js", "frontend/src/Words.test.tsx", "frontend/src/tests/fakes.ts"],
)
def test_a_test_file_is_not_read(tmp_path: Path, name: str):
    root = written(tmp_path, name, 'message.replace("{detail}", detail);\n')

    assert leaks(root) == []
