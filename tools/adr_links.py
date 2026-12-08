"""Fail when an ADR that amends another ADR is not linked from the amended one.

For each file of docs/adr/ whose text says `amends ADR NNNN` (one or several numbers, as in
`amends ADR 0003, 0004, 0011 and 0013`), the file of each ADR named must contain
`Amended by [ADR <this number>]`. Prints the missing pairs and exits 1.

Usage: python3 tools/adr_links.py [DIR]   (default docs/adr)
"""

import re
import sys
from pathlib import Path

DEFAULT_DIR = Path(__file__).resolve().parents[1] / "docs" / "adr"
_AMENDS = re.compile(r"amends\s+ADR\s+(\d{4}(?:\s*(?:,|and|&)\s*(?:ADR\s+)?\d{4})*)", re.IGNORECASE)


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


def main(argv: list[str]) -> int:
    pairs = missing_links(Path(argv[0]) if argv else DEFAULT_DIR)
    for number, amended in pairs:
        print(f"{number} -> {amended}: ADR {amended} has no `Amended by [ADR {number}]`")
    return 1 if pairs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
