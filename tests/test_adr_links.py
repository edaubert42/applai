from pathlib import Path

import pytest
from adr_links import main

ROOT = Path(__file__).parents[1]


@pytest.fixture
def adr(tmp_path: Path) -> Path:
    """A temporary docs/adr/ with ADR 0011 and 0013 and an ADR 0014 amending them."""
    directory = tmp_path / "docs" / "adr"
    directory.mkdir(parents=True)
    for number in ("0003", "0004", "0011", "0013"):
        (directory / f"{number}-rule.md").write_text(f"# {number}\n\nA rule.\n")
    return directory


def test_an_amended_adr_without_a_back_link_fails_and_names_the_pair(
    adr: Path, capsys: pytest.CaptureFixture[str]
):
    (adr / "0014-copilot.md").write_text("# 0014\n\nThis amends ADR 0011.\n")

    assert main([str(adr)]) == 1
    assert "0014 -> 0011" in capsys.readouterr().out


def test_the_back_link_makes_it_pass(adr: Path):
    (adr / "0014-copilot.md").write_text("# 0014\n\nThis amends ADR 0011.\n")
    (adr / "0011-rule.md").write_text("# 0011\n\nAmended by [ADR 0014](0014-copilot.md): x.\n")

    assert main([str(adr)]) == 0


def test_a_list_of_numbers_is_read_as_each_one_checked(
    adr: Path, capsys: pytest.CaptureFixture[str]
):
    (adr / "0014-copilot.md").write_text("# 0014\n\nThis amends ADR 0003, 0004, 0011 and 0013:\n")
    (adr / "0004-rule.md").write_text("Amended by [ADR 0014](0014-copilot.md).\n")

    assert main([str(adr)]) == 1
    out = capsys.readouterr().out
    assert "0014 -> 0003" in out
    assert "0014 -> 0011" in out
    assert "0014 -> 0013" in out
    assert "0014 -> 0004" not in out


def test_an_amended_adr_with_no_file_fails(adr: Path, capsys: pytest.CaptureFixture[str]):
    (adr / "0014-copilot.md").write_text("This amends ADR 0099.\n")

    assert main([str(adr)]) == 1
    assert "0014 -> 0099" in capsys.readouterr().out


def test_main_adr_directory_passes():
    assert main([str(ROOT / "docs" / "adr")]) == 0
