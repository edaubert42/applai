import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
PATTERNS = ("frontend/src/locales/*.json", "extension/locales/*.js")
# Every string is matched, so a colon inside a message is never taken for a key's.
STRING = re.compile(r'"(?:[^"\\]|\\.)*"(?P<colon>\s*:(?P<gap>\s*))?')


def _files(root: Path) -> list[Path]:
    return sorted(path for pattern in PATTERNS for path in root.glob(pattern))


def _badly_spaced(root: Path) -> list[str]:
    """`file:line` of each key whose colon is followed by neither one space nor a line break."""
    return [
        f"{path.relative_to(root).as_posix()}:{number}"
        for path in _files(root)
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        for match in STRING.finditer(line)
        if match["colon"] and match["gap"] != " " and match.end() != len(line)
    ]


def _locale(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_an_entry_without_its_one_space_is_reported_with_its_file_and_line(tmp_path: Path):
    _locale(tmp_path, "frontend/src/locales/en.json", '{\n  "a": "A",\n  "key":"value"\n}\n')
    _locale(
        tmp_path,
        "extension/locales/fr.js",
        'export default {\n  "a":  "A",\n  "b":\t"B",\n  "c": "C", "d":"D",\n};\n',
    )

    assert _badly_spaced(tmp_path) == [
        "extension/locales/fr.js:2",
        "extension/locales/fr.js:3",
        "extension/locales/fr.js:4",
        "frontend/src/locales/en.json:3",
    ]


def test_a_colon_in_a_message_or_a_value_on_the_next_line_passes(tmp_path: Path):
    _locale(
        tmp_path,
        "frontend/src/locales/en.json",
        '{\n  "a:b": "Note:this",\n  "quoted": "He said \\":\\" twice",\n'
        '  "long":\n    "Next line:the value"\n}\n',
    )

    assert _badly_spaced(tmp_path) == []


def test_every_locale_entry_has_one_space_after_its_colon():
    assert {path.name for path in _files(ROOT)} >= {"en.json", "fr.json", "en.js", "fr.js"}
    assert _badly_spaced(ROOT) == []
