"""Fail on a missing back-link between ADRs, or on a citation of an ADR that does not exist.

For each file of docs/adr/ whose text says `amends ADR NNNN` (one or several numbers, as in
`amends ADR 0003, 0004, 0011 and 0013`), the file of each ADR named must contain
`Amended by [ADR <this number>]`.

In each tracked file outside tests/, every number cited as `ADR NNNN` and every link to
`adr/NNNN-name.md` (between ADRs, `NNNN-name.md`) must have its file in docs/adr/.

Prints what is missing and exits 1.

Usage: python3 tools/adr_links.py [DIR]   (default docs/adr, of the repository DIR/../..)
"""

import re
import subprocess
import sys
from pathlib import Path

DEFAULT_DIR = Path(__file__).resolve().parents[1] / "docs" / "adr"
# A citation may wrap onto the next line of a comment; `#1090` is an issue, not a comment mark.
_GAP = r"(?:\n[ \t]*(?:#|//|\*)(?=\s)|\s)"
_NUMBERS = rf"\d{{4}}(?:{_GAP}*(?:,|and|&){_GAP}*(?:ADR{_GAP}+)?\d{{4}})*"
_AMENDS = re.compile(rf"amends\s+ADR\s+({_NUMBERS})", re.IGNORECASE)
_CITATION = re.compile(rf"\bADRs?{_GAP}+({_NUMBERS})")
_LINK = re.compile(r"\badr/(\d{4}-[\w-]+\.md)")
_SIBLING_LINK = re.compile(r"\]\((?:\./)?(\d{4}-[\w-]+\.md)")


def missing_links(directory: Path) -> list[tuple[str, str]]:
    """The (amending number, amended number) pairs whose amended ADR lacks the back-link."""
    files = {path.name[:4]: path for path in sorted(directory.glob("[0-9][0-9][0-9][0-9]-*.md"))}
    missing: set[tuple[str, str]] = set()
    for number, path in files.items():
        for match in _AMENDS.finditer(path.read_text(encoding="utf-8")):
            for amended in re.findall(r"\d{4}", match.group(1)):
                target = files.get(amended)
                if target is None or f"Amended by [ADR {number}]" not in target.read_text(
                    encoding="utf-8"
                ):
                    missing.add((number, amended))
    return sorted(missing)


def missing_adrs(directory: Path) -> list[tuple[str, str]]:
    """The (tracked file, cited number or linked name) pairs with no file in `directory`."""
    root = directory.parents[1]
    listed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True, text=True
    )
    numbers = {path.name[:4] for path in directory.glob("[0-9][0-9][0-9][0-9]-*.md")}
    missing: set[tuple[str, str]] = set()
    for name in filter(None, listed.stdout.split("\0")):
        path = root / name
        if name.startswith("tests/") or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for match in _CITATION.finditer(text):
            for number in re.findall(r"\d{4}", match.group(1)):
                if number not in numbers:
                    missing.add((name, f"ADR {number}"))
        links = _LINK.findall(text)
        if path.parent == directory:
            links += _SIBLING_LINK.findall(text)
        missing.update((name, link) for link in links if not (directory / link).is_file())
    return sorted(missing)


def main(argv: list[str]) -> int:
    directory = Path(argv[0]).resolve() if argv else DEFAULT_DIR
    pairs = missing_links(directory)
    for number, amended in pairs:
        print(f"{number} -> {amended}: ADR {amended} has no `Amended by [ADR {number}]`")
    absent = missing_adrs(directory)
    for name, cited in absent:
        print(f"{name}: {cited} has no file in docs/adr/")
    return 1 if pairs or absent else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
