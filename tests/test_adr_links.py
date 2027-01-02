import subprocess
from pathlib import Path

import pytest
from adr_links import main

ROOT = Path(__file__).parents[1]


@pytest.fixture
def adr(tmp_path: Path) -> Path:
    """The docs/adr/ of a temporary repository, with ADR 0003, 0004, 0011 and 0013."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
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


def track(adr: Path, name: str, text: str) -> None:
    root = adr.parents[1]
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", name], check=True)


@pytest.mark.parametrize("name", ["src/applai/send.py", "tools/send.py"])
def test_a_cited_adr_with_no_file_fails_and_names_the_file_and_number(
    adr: Path, name: str, capsys: pytest.CaptureFixture[str]
):
    track(adr, name, "# Sending is a human decision (ADR 0099).\n")

    assert main([str(adr)]) == 1
    assert f"{name}: ADR 0099" in capsys.readouterr().out


@pytest.mark.parametrize(
    "text",
    [
        "ADR 0003, 0099",
        "ADR 0003 and 0099",
        "ADRs 0003 & ADR 0099",
        "(ADR\n    0099)",
        "# see ADR\n# 0099",
        "// ADR 0003,\n// 0099",
    ],
)
def test_a_missing_number_in_a_list_or_a_wrapped_citation_fails(
    adr: Path, text: str, capsys: pytest.CaptureFixture[str]
):
    track(adr, "src/rule.py", text)

    assert main([str(adr)]) == 1
    out = capsys.readouterr().out
    assert "src/rule.py: ADR 0099" in out
    assert "0003" not in out


@pytest.mark.parametrize(
    ("name", "link"),
    [
        ("CLAUDE.md", "docs/adr/0099-none.md"),
        ("docs/plan.md", "adr/0099-none.md"),
        ("docs/plan.md", "adr/0003-another-name.md"),
        ("docs/adr/0004-rule.md", "0099-none.md"),
        ("docs/adr/0004-rule.md", "./0003-another-name.md#why"),
    ],
)
def test_a_link_to_an_adr_file_that_does_not_exist_fails(
    adr: Path, name: str, link: str, capsys: pytest.CaptureFixture[str]
):
    track(adr, name, f"See [the rule]({link}).\n")

    assert main([str(adr)]) == 1
    assert f"{name}: {link.split('/')[-1].split('#')[0]}" in capsys.readouterr().out


def test_citations_and_links_of_existing_adrs_pass(adr: Path):
    track(adr, "CLAUDE.md", "ADR 0003, 0004 and [ADR 0011](docs/adr/0011-rule.md).\n")
    track(adr, "docs/adr/0004-rule.md", "Amended by [ADR 0011](0011-rule.md).\n")

    assert main([str(adr)]) == 0


def test_an_issue_number_after_a_citation_is_not_an_adr(adr: Path):
    track(adr, "src/rule.py", "(ADR 0003, #1090) and ADR 0004 and\n#1090 too.\n")

    assert main([str(adr)]) == 0


def test_a_missing_adr_named_under_tests_passes(adr: Path):
    track(adr, "tests/test_rule.py", "text = 'ADR 0099, adr/0099-none.md'\n")

    assert main([str(adr)]) == 0


def test_when_git_cannot_list_the_files_the_check_does_not_pass(tmp_path: Path):
    directory = tmp_path / "docs" / "adr"
    directory.mkdir(parents=True)

    with pytest.raises(subprocess.CalledProcessError):
        main([str(directory)])
