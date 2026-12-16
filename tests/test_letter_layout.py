"""The letter reads as a printed letter: justified paragraphs, French spacing, a signature apart."""

from pathlib import Path

import yaml
from pypdf import PdfReader
from pypdf.generic import ContentStream
from sqlalchemy import Engine
from test_letter import (  # type: ignore[import-not-found]
    _checked,  # pyright: ignore[reportPrivateUsage]
    _pdf,  # pyright: ignore[reportPrivateUsage]
    _plan,  # pyright: ignore[reportPrivateUsage]
    data_dir,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    engine,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)

LONG = (
    "Comprendre le métier, trouver où l'IA aide, l'intégrer et l'améliorer : c'est ce que je "
    "préfère. C'est ce qui m'attire dans ce stage chez Pivoine Analytics : partir des processus "
    "de l'équipe pour automatiser ce qui peut l'être, puis aider les équipes à s'en servir au "
    "quotidien : sur 9 000 alertes par jour, environ 70 % étaient écartées automatiquement."
)
CLOSING = "Je vous prie d'agréer, Madame, Monsieur, mes salutations distinguées."


def _lines(pdf: PdfReader) -> list[tuple[float, float, float]]:
    """Each line of text as (top, x of its first glyph, x of its last glyph), top to bottom:
    Chromium starts a line with Tm and places each next glyph with Td."""
    page = pdf.pages[0]
    lines: list[list[float]] = []
    for operands, operator in ContentStream(page.get_contents(), pdf).operations:
        if operator == b"Tm":
            lines.append([float(operands[5]), float(operands[4]), float(operands[4])])
        elif operator == b"Td" and lines:
            lines[-1][2] += float(operands[0])
    return [(top, first, last) for top, first, last in lines]


def _letter(*paragraphs: str) -> str:
    return "\n\n".join(["Madame, Monsieur,", *paragraphs, f"{CLOSING}\nJeanne Dupont"])


def test_a_letters_paragraph_is_justified(data_dir: Path, engine: Engine):  # noqa: F811
    application_id = _checked(engine, None, _letter(LONG))

    _plan(data_dir, engine, application_id)

    lines = _lines(_pdf(data_dir, application_id))
    right_edge = next(last for _, first, last in lines if first > 0)  # the date, set right
    # the long paragraph's lines but its last, which stops short: ragged, these end 6 to 20 short
    wrapped = [last for _, first, last in lines if first == 0 and last > right_edge * 0.8]
    assert len(wrapped) >= 3
    assert all(abs(last - right_edge) <= 6 for last in wrapped), (right_edge, wrapped)


def test_a_french_letter_keeps_a_colon_a_percent_and_a_number_on_their_words_line(
    data_dir: Path,  # noqa: F811
    engine: Engine,  # noqa: F811
):
    application_id = _checked(engine, None, _letter(LONG))

    _plan(data_dir, engine, application_id)

    text = _pdf(data_dir, application_id).pages[0].extract_text()
    assert (
        "améliorer\N{NO-BREAK SPACE}: c'est" in text
        and "Analytics\N{NO-BREAK SPACE}: partir" in text
        and "9\N{NO-BREAK SPACE}000 alertes" in text
        and "70\N{NO-BREAK SPACE}%" in text
    )


def test_the_signature_stands_a_blank_line_below_the_closing(data_dir: Path, engine: Engine):  # noqa: F811
    application_id = _checked(engine, None, _letter("Je serais heureuse d'en parler."))

    _plan(data_dir, engine, application_id)

    *_, closing, signature = [top for top, *_ in _lines(_pdf(data_dir, application_id))]
    assert signature - closing > 25, (closing, signature)  # one line is 20 apart


def test_the_header_gives_the_linkedin_and_github_of_the_profiles_base_answers(
    data_dir: Path,  # noqa: F811
    engine: Engine,  # noqa: F811
):
    profile = yaml.safe_load((data_dir / "profile.yaml").read_text(encoding="utf-8"))
    for key, url in (("linkedin", "https://www.linkedin.com/in/jeanne-dupont"),
                     ("github", "https://github.com/jeanne-dupont")):  # fmt: skip
        profile["base_answers"][key] = {"fr": url, "en": url}
    (data_dir / "profile.yaml").write_text(yaml.safe_dump(profile, allow_unicode=True))
    application_id = _checked(engine, None, _letter("Je serais heureuse d'en parler."))

    _plan(data_dir, engine, application_id)

    text = _pdf(data_dir, application_id).pages[0].extract_text()
    assert "linkedin.com/in/jeanne-dupont | github.com/jeanne-dupont" in text
    assert text.index("github.com/jeanne-dupont") < text.index("Madame, Monsieur,")


def test_the_header_gives_city_and_country_then_phone_and_email(
    data_dir: Path,  # noqa: F811
    engine: Engine,  # noqa: F811
):
    profile = yaml.safe_load((data_dir / "profile.yaml").read_text(encoding="utf-8"))
    profile["identity"]["country"] = "France"
    (data_dir / "profile.yaml").write_text(yaml.safe_dump(profile, allow_unicode=True))
    application_id = _checked(engine, None, _letter("Je serais heureuse d'en parler."))

    _plan(data_dir, engine, application_id)

    text = _pdf(data_dir, application_id).pages[0].extract_text()
    phone, email = profile["identity"]["phone"], profile["identity"]["email"]
    assert f"Jeanne Dupont\nLyon, France\n{phone} | {email}" in text, text[:120]
