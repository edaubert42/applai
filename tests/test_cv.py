import io
import re
from pathlib import Path
from typing import Any

import pytest
from demo_candidate import data_dir as data_dir  # fixture
from helpers import edit_cv_source
from pdf_fonts import embedded_fonts
from pypdf import PdfReader

from applai.cli import main
from applai.texts.cv import render_cv
from applai.texts.pdf.cv_source import Change, CvError

NO_BREAK_SPACE = chr(0xA0)


def _text(pdf: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)


def _images(pdf: bytes) -> int:
    return len(re.findall(rb"/Subtype\s*/Image\b", pdf))


def _build(out: Path, *argv: str) -> None:
    main(["cv", "build", "--lang", "fr", "--contract", "permanent", *argv, "--out", str(out)])


def test_the_demo_french_cv_is_one_valid_page_with_the_headline_and_french_typography(
    data_dir: Path,
) -> None:
    rendered = render_cv(data_dir, "fr", "permanent")

    assert rendered.pdf.startswith(b"%PDF-")
    assert rendered.checks.pages == 1
    assert rendered.checks.problems == []
    assert rendered.checks.free_mm > 0
    text = _text(rendered.pdf)
    assert "Jeanne Dupont" in text
    assert "Ingénieure data, pipelines de données fiables" in text
    assert f"{NO_BREAK_SPACE}:" in text


def test_a_source_with_an_em_dash_is_reported_and_the_command_fails(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edit_cv_source(data_dir, lambda source: source["skills"][0].update(text="Python — SQL"))

    checks = render_cv(data_dir, "fr", "permanent").checks
    out = tmp_path / "cv.pdf"
    with pytest.raises(SystemExit) as exit:
        _build(out)

    assert checks.dashes == 1
    assert any("U+2014" in problem for problem in checks.problems)
    assert exit.value.code == 1
    assert "FAIL" in capsys.readouterr().out


def test_a_source_made_too_long_is_two_pages_and_the_command_fails(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Many small entries, so the length does not hang on where one long entry breaks.
    edit_cv_source(data_dir, lambda source: source.update(projects=source["projects"] * 10))

    checks = render_cv(data_dir, "fr", "permanent").checks
    with pytest.raises(SystemExit) as exit:
        _build(tmp_path / "cv.pdf")

    assert checks.pages == 2
    assert any("2 pages" in problem for problem in checks.problems)
    assert exit.value.code == 1
    assert "FAIL" in capsys.readouterr().out


def test_a_title_line_that_takes_two_lines_fails_the_checks_like_a_second_page(
    data_dir: Path,
) -> None:
    # Capitals are wide: 44 of them and the internship's suffix wrap beside the photo.
    title = "WORKFLOW AUTOMATION AND DATA QUALITY MANAGER"

    one_line = render_cv(data_dir, "fr", "internship", headline=title).checks
    two_lines = render_cv(data_dir, "fr", "internship", photo=True, headline=title).checks

    assert (one_line.title_lines, one_line.problems) == (1, [])
    assert (two_lines.pages, two_lines.title_lines) == (1, 2)
    assert two_lines.problems == ["the title line takes 2 lines, expected 1"]


def test_the_command_prints_pages_and_free_space_then_ok(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out" / "cv.pdf"

    _build(out)

    printed = capsys.readouterr().out
    assert re.search(r"pages: 1\b", printed)
    assert re.search(r"free space: \d+(\.\d+)? mm", printed)
    assert printed.strip().endswith("OK")
    assert out.read_bytes().startswith(b"%PDF-")


def test_with_a_photo_the_pdf_holds_one_image(data_dir: Path) -> None:
    without = render_cv(data_dir, "fr", "permanent")
    with_photo = render_cv(data_dir, "fr", "permanent", photo=True)

    assert _images(without.pdf) == 0
    assert _images(with_photo.pdf) == 1
    assert with_photo.checks.pages == 1


def test_a_photo_without_photo_jpg_is_refused_naming_the_file(
    data_dir: Path, tmp_path: Path
) -> None:
    (data_dir / "cv" / "photo.jpg").unlink()
    out = tmp_path / "cv.pdf"

    with pytest.raises(CvError, match=r"photo\.jpg"):
        render_cv(data_dir, "fr", "permanent", photo=True)
    with pytest.raises(SystemExit, match=r"photo\.jpg"):
        _build(out, "--photo")

    assert not out.exists()


@pytest.mark.parametrize(
    ("where", "key"),
    [
        (("name",), "name"),
        (("contact", "phone"), "contact.phone"),
        (("summary",), "summary"),
        (("titles", "skills"), "titles.skills"),
        (("experience", 0, "dates"), "experience[0].dates"),
        (("education", 0, "school"), "education[0].school"),
    ],
)
def test_a_source_missing_a_key_is_refused_with_its_name_and_no_pdf(
    data_dir: Path, tmp_path: Path, where: tuple[str | int, ...], key: str
) -> None:
    def remove(source: dict[str, Any]) -> None:
        node: Any = source
        for part in where[:-1]:
            node = node[part]
        del node[where[-1]]

    edit_cv_source(data_dir, remove)
    out = tmp_path / "cv.pdf"

    with pytest.raises(CvError, match=re.escape(key)):
        render_cv(data_dir, "fr", "permanent")
    with pytest.raises(SystemExit, match=re.escape(key)):
        _build(out)

    assert not out.exists()


def test_a_contract_with_no_headline_is_refused_with_the_key_and_no_pdf(
    data_dir: Path, tmp_path: Path
) -> None:
    out = tmp_path / "cv.pdf"

    with pytest.raises(CvError, match=r"headlines\.apprenticeship"):
        render_cv(data_dir, "fr", "apprenticeship")
    with pytest.raises(SystemExit, match=r"headlines\.apprenticeship"):
        main(["cv", "build", "--lang", "fr", "--contract", "apprenticeship", "--out", str(out)])

    assert not out.exists()


def test_the_summary_of_a_contract_replaces_the_default_one(data_dir: Path) -> None:
    text = _text(render_cv(data_dir, "fr", "freelance").pdf).replace(NO_BREAK_SPACE, " ")

    assert "Disponible sous un mois" in text
    assert "Je cherche un poste" not in text


def test_the_english_demo_cv_is_one_page_too(data_dir: Path) -> None:
    rendered = render_cv(data_dir, "en", "permanent")

    assert rendered.checks.pages == 1
    assert rendered.checks.problems == []
    assert "Data engineer, reliable data pipelines" in _text(rendered.pdf)


def test_two_bullets_are_further_apart_than_the_lines_of_one_bullet(data_dir: Path) -> None:
    def write_bullets(source: dict[str, Any]) -> None:
        source["experience"][0]["bullets"] = ["Alpha " + "mot " * 40 + "beta", "Gamma"]

    edit_cv_source(data_dir, write_bullets)
    heights: dict[str, float] = {}

    def note_height(text: str, _cm: Any, tm: list[float], _font: Any, _size: Any) -> None:
        for word in ("Alpha", "beta", "Gamma"):
            if word in text:
                heights[word] = tm[5]

    rendered = render_cv(data_dir, "fr", "permanent")
    PdfReader(io.BytesIO(rendered.pdf)).pages[0].extract_text(visitor_text=note_height)

    line = abs(heights["Alpha"] - heights["beta"])
    assert abs(heights["beta"] - heights["Gamma"]) > line + 1  # CSS pixels


def test_the_cv_embeds_the_font_shipped_with_applai_and_no_other(data_dir: Path) -> None:
    rendered = render_cv(data_dir, "fr", "permanent")

    assert embedded_fonts(rendered.pdf) == {"GoogleSans-Regular"}


def test_a_company_written_with_its_sector_keeps_its_text_in_order(data_dir: Path) -> None:
    def add_sector(source: dict[str, Any]) -> None:
        source["experience"][0]["company"] = "Transports Exemple - logistique, Lyon"

    edit_cv_source(data_dir, add_sector)

    rendered = render_cv(data_dir, "fr", "permanent")

    assert rendered.checks.pages == 1
    assert "Transports Exemple - logistique" in _text(rendered.pdf)


def test_the_same_cv_rendered_twice_is_printed_once(data_dir: Path) -> None:
    first = render_cv(data_dir, "fr", "permanent")

    assert render_cv(data_dir, "fr", "permanent") is first


def test_a_change_whose_old_text_the_source_no_longer_has_is_refused_with_its_path_and_no_pdf(
    data_dir: Path,
) -> None:
    path = "experience[0].bullets[0]"
    reword = Change("reword", path, old="A bullet the source does not hold", new="Reworded")

    with pytest.raises(CvError, match=re.escape(path)):
        render_cv(data_dir, "fr", "permanent", changes=[reword])
