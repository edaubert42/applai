"""The scan's order lives above watch (ADR 0018): no file of the move is over the cap, and the
README says what pipeline/ and watch/scan.py hold."""

from pathlib import Path

ROOT = Path(__file__).parents[1]
SRC = ROOT / "src" / "applai"
CAP = 500


def test_no_file_the_scan_lives_in_is_over_500_lines() -> None:
    files = {
        "watch/scan.py": SRC / "watch" / "scan.py",
        "pipeline/scan.py": SRC / "pipeline" / "scan.py",
        "pipeline/scanner.py": SRC / "pipeline" / "scanner.py",
    }

    lengths = {name: len(path.read_text().splitlines()) for name, path in files.items()}

    assert {name: length for name, length in lengths.items() if length > CAP} == {}


def test_the_readme_says_what_pipeline_and_watch_scan_hold() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert "the scan's order" in readme
    assert "scan.py: Watch" in readme
