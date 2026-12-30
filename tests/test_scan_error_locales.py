import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SOURCES = ROOT / "src" / "applai" / "watch"
LOCALES = ROOT / "frontend" / "src" / "locales"
LANGUAGES = ("en", "fr")
CODE = r"(?<!\[)[\"']({stem}_[a-z_]+)"  # a dict key (row["notion_status"]) is not a code


def _codes(sources: Path) -> set[str]:
    """The codes the scan sources declare or raise: a module's literals that start with its name
    (linkedin_offer in linkedin.py, ats_search_blocked in ats_search.py), and the scan's own,
    which are LinkedIn's."""
    reads = [(path, path.stem) for path in sources.rglob("*.py")]
    reads += [(sources / "scan.py", "linkedin")]
    return {
        code
        for path, stem in reads
        if path.exists()
        for code in re.findall(CODE.format(stem=stem), path.read_text(encoding="utf-8"))
    }


def _missing(sources: Path, locales: Path) -> dict[str, list[str]]:
    """Per language, the codes that have no `message.<code>` key in its locale."""
    codes = _codes(sources)
    words = {
        language: json.loads((locales / f"{language}.json").read_text(encoding="utf-8"))
        for language in LANGUAGES
    }
    return {
        language: sorted(code for code in codes if f"message.{code}" not in words[language])
        for language in LANGUAGES
    }


def test_the_codes_read_include_the_ats_search_and_the_linkedin_ones():
    assert _codes(SOURCES) >= {
        "ats_search_blocked",
        "efinancialcareers_blocked",
        "glassdoor_unreadable",
        "wttj_signed_out",
        "linkedin_not_set",
        "linkedin_not_read",
        "linkedin_offer",
        "linkedin_stopped",
        "linkedin_reads_stopped",
        "linkedin_search_refused",
        "linkedin_search_not_loaded",
        "linkedin_search_no_list",
        "linkedin_search_full",
        "linkedin_search_refused_account",
        "linkedin_search_no_list_account",
        "linkedin_search_account",
        "linkedin_search_limit",
        "linkedin_search_titles",
        "linkedin_search_unreadable",
    }


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_code_a_scan_source_can_record_has_a_sentence_in_the_page(language: str):
    assert _missing(SOURCES, LOCALES)[language] == []


@pytest.fixture
def sources(tmp_path: Path) -> Path:
    directory = tmp_path / "watch"
    directory.mkdir()
    (directory / "fictional_board.py").write_text(
        'BLOCKED = "fictional_board_blocked"\nrow["fictional_board_rank"] = 1\n', encoding="utf-8"
    )
    return directory


def _locales(tmp_path: Path, **keys: dict[str, str]) -> Path:
    directory = tmp_path / "locales"
    directory.mkdir()
    for language in LANGUAGES:
        words = json.dumps(keys.get(language, {}))
        (directory / f"{language}.json").write_text(words, encoding="utf-8")
    return directory


def test_a_code_missing_in_both_locales_is_reported(sources: Path, tmp_path: Path):
    assert _missing(sources, _locales(tmp_path)) == {
        "en": ["fictional_board_blocked"],
        "fr": ["fictional_board_blocked"],
    }


def test_a_code_missing_in_french_only_is_reported(sources: Path, tmp_path: Path):
    locales = _locales(tmp_path, en={"message.fictional_board_blocked": "Blocked."})
    assert _missing(sources, locales) == {"en": [], "fr": ["fictional_board_blocked"]}
