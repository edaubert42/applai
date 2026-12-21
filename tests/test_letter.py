"""Filling renders the cover letter as a letter: header, place and date, recipient, subject."""

import io
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pdf_fonts import embedded_fonts
from pivoine_filling import (
    IDENTITY,
    LETTER_FILE,
    NOON,
    QUESTION,
    answered_application,
    stored_application,
)
from pypdf import PdfReader
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.form.filling import FillingError, plan_fill
from applai.models import DraftAnswer, Offer
from applai.profile import load_profile

ENGLISH = "We are looking for a data engineer to build the pipelines of our team, with you."
FIRST = "Votre suivi des prêts m'intéresse, et j'ai bâti une prévision des délais."
SECOND = "Je serais heureuse d'en parler avec votre équipe."
_ENDS = {"fr": ("Madame, Monsieur,", "Cordialement,"), "en": ("Dear Hiring Team,", "Kind regards,")}


@pytest.fixture
def data_dir(candidate_dir: Path) -> Path:
    return candidate_dir


def _letter(lang: str, *paragraphs: str) -> str:
    greeting, sign_off = _ENDS[lang]
    return "\n\n".join([greeting, *paragraphs, f"{sign_off}\nJeanne Dupont"])


def _checked(engine: Engine, description: str | None, letter: str, url: str | None = None) -> int:
    """A Pivoine Analytics application, its letter checked as `letter`: its id."""
    application_id = answered_application(engine, [*IDENTITY, QUESTION, LETTER_FILE])
    with Session(engine) as session, session.begin():
        offer = session.get_one(Offer, stored_application(engine, application_id).offer_id)
        offer.description = description
        offer.url = url or offer.url
        answer = session.query(DraftAnswer).filter_by(kind="cover_letter").one()
        answer.edited_text = letter
    return application_id


def _plan(data_dir: Path, engine: Engine, application_id: int, now: datetime = NOON) -> None:
    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id,
              load_profile(data_dir), clock=lambda: now)  # fmt: skip


def _pdf(data_dir: Path, application_id: int) -> PdfReader:
    path = data_dir / "applications" / str(application_id) / "cover_letter.pdf"
    return PdfReader(io.BytesIO(path.read_bytes()))


def _in_order(text: str, *parts: str) -> None:
    """Each part is in the text, after the one before it."""
    position = 0
    for part in parts:
        found = text.find(part, position)
        assert found >= 0, f"{part!r} is missing or out of order"
        position = found + len(part)


def test_a_french_offers_letter_is_one_a4_page_laid_out_as_a_letter(data_dir: Path, engine: Engine):
    application_id = _checked(engine, None, _letter("fr", FIRST, SECOND))

    _plan(data_dir, engine, application_id)

    pdf = _pdf(data_dir, application_id)
    assert len(pdf.pages) == 1
    assert [round(float(side) / 72 * 25.4) for side in pdf.pages[0].mediabox[2:]] == [210, 297]
    _in_order(
        pdf.pages[0].extract_text(), "Jeanne Dupont", "Lyon", "jeanne.dupont@example.org",
        "20 novembre 2026", "Pivoine Analytics", "Objet : Data engineer",
        "Madame, Monsieur,", FIRST, SECOND, "Cordialement,", "Jeanne Dupont",
    )  # fmt: skip


def test_an_english_offers_letter_has_its_date_and_subject_in_english(
    data_dir: Path, engine: Engine
):
    application_id = _checked(engine, ENGLISH, _letter("en", "I built delivery forecasts."))

    _plan(data_dir, engine, application_id)

    pdf = _pdf(data_dir, application_id)
    assert len(pdf.pages) == 1
    _in_order(
        pdf.pages[0].extract_text(), "Jeanne Dupont", "Lyon", "20 November 2026",
        "Pivoine Analytics", "Subject: Data engineer", "Dear Hiring Team,",
        "I built delivery forecasts.", "Kind regards,",
    )  # fmt: skip


def test_the_letters_subject_holds_the_offers_title_in_the_masculine_form_without_h_f(
    data_dir: Path, engine: Engine
):
    application_id = _checked(engine, None, _letter("fr", FIRST))
    with Session(engine) as session, session.begin():
        offer = session.get_one(Offer, stored_application(engine, application_id).offer_id)
        offer.title = "Ingénieur(e) data H/F"

    _plan(data_dir, engine, application_id)

    text = _pdf(data_dir, application_id).pages[0].extract_text()
    assert "Objet : Ingénieur data" in text and "H/F" not in text and "(e)" not in text


def test_the_letters_subject_has_no_middle_dot_of_inclusive_writing(data_dir: Path, engine: Engine):
    application_id = _checked(engine, None, _letter("fr", FIRST))
    with Session(engine) as session, session.begin():
        offer = session.get_one(Offer, stored_application(engine, application_id).offer_id)
        offer.title = "Agentic Coder / Développeur·se augmenté·e par l'IA (H/F)"

    _plan(data_dir, engine, application_id)

    text = " ".join(_pdf(data_dir, application_id).pages[0].extract_text().split())
    assert "Objet : Agentic Coder / Développeur augmenté par l'IA" in text
    assert "·" not in text


def test_the_letters_subject_has_no_third_part_of_a_gender_marker(data_dir: Path, engine: Engine):
    application_id = _checked(engine, None, _letter("fr", FIRST))
    with Session(engine) as session, session.begin():
        offer = session.get_one(Offer, stored_application(engine, application_id).offer_id)
        offer.title = "Stage - Assistant(e) IA - Northwind - Mars 2027 - H/F/X"

    _plan(data_dir, engine, application_id)

    text = " ".join(_pdf(data_dir, application_id).pages[0].extract_text().split())
    assert "Objet : Stage - Assistant IA - Northwind - Mars 2027 Madame" in text
    assert "/X" not in text


@pytest.mark.parametrize(
    ("day", "dated"),
    [(1, "le 1er mars 2027"), (2, "le 2 mars 2027"), (11, "le 11 mars 2027")],
    ids=["first", "second", "eleventh"],
)  # fmt: skip
def test_a_french_letter_writes_the_first_of_the_month_as_1er(
    data_dir: Path, engine: Engine, day: int, dated: str
):
    application_id = _checked(engine, None, _letter("fr", FIRST))

    _plan(data_dir, engine, application_id, datetime(2027, 3, day, 12, 0, tzinfo=UTC))

    text = " ".join(_pdf(data_dir, application_id).pages[0].extract_text().split())
    assert f"Lyon, {dated}" in text


def test_an_english_letter_writes_the_first_of_the_month_as_a_plain_number(
    data_dir: Path, engine: Engine
):
    application_id = _checked(engine, ENGLISH, _letter("en", "I built delivery forecasts."))

    _plan(data_dir, engine, application_id, datetime(2027, 3, 1, 12, 0, tzinfo=UTC))

    text = " ".join(_pdf(data_dir, application_id).pages[0].extract_text().split())
    assert "Lyon, 1 March 2027" in text


def test_a_letter_over_one_page_fails_filling_and_a_shorter_one_succeeds_on_retry(
    data_dir: Path, engine: Engine
):
    application_id = _checked(engine, None, _letter("fr", FIRST))
    _plan(data_dir, engine, application_id)  # a letter that fit: its PDF is on disk
    path = data_dir / "applications" / str(application_id) / "cover_letter.pdf"
    assert path.is_file()
    with Session(engine) as session, session.begin():
        session.query(DraftAnswer).filter_by(kind="cover_letter").one().edited_text = _letter(
            "fr", *[f"{FIRST} {SECOND}"] * 30
        )

    with pytest.raises(FillingError):
        _plan(data_dir, engine, application_id)

    failed = stored_application(engine, application_id)
    assert (failed.state, failed.fill_plan) == ("answers_checked", None)
    assert "cover letter" in (failed.fill_error or "") and "pages" in (failed.fill_error or "")
    assert not path.exists()

    with Session(engine) as session, session.begin():
        session.query(DraftAnswer).filter_by(kind="cover_letter").one().edited_text = _letter(
            "fr", SECOND
        )
    _plan(data_dir, engine, application_id)

    retried = stored_application(engine, application_id)
    assert retried.fill_error is None and retried.fill_plan is not None
    assert len(_pdf(data_dir, application_id).pages) == 1


def test_the_letter_embeds_the_font_shipped_with_applai_and_no_other(
    data_dir: Path, engine: Engine
):
    application_id = _checked(engine, None, _letter("fr", FIRST, SECOND))

    _plan(data_dir, engine, application_id)

    letter = data_dir / "applications" / str(application_id) / "cover_letter.pdf"
    assert embedded_fonts(letter.read_bytes()) == {"GoogleSans-Regular"}


def _text(
    data_dir: Path, engine: Engine, description: str | None, lang: str, url: str | None = None
) -> str:
    """The letter PDF's text, whitespace-joined, for an offer with this description and URL."""
    application_id = _checked(engine, description, _letter(lang, FIRST), url)
    _plan(data_dir, engine, application_id)
    return " ".join(_pdf(data_dir, application_id).pages[0].extract_text().split())


@pytest.mark.parametrize(
    "written",
    ["RÉF.:2026-000123", "Référence 2026-000123", "réf. 2026-000123", "ref. 2026-000123",
     "REFERENCE: 2026-000123", "Ref 2026-000123 et plus", "réf. 2026-000123. Réf. 2027-9"],
    ids=["glued", "referenceaccent", "ref-accent", "ref", "upper", "case", "first-wins"],
)  # fmt: skip
def test_a_french_letters_subject_names_the_offers_reference(
    data_dir: Path, engine: Engine, written: str
):
    text = _text(data_dir, engine, f"Nous cherchons un profil. {written}", "fr")

    assert "Objet : Data engineer (réf. 2026-000123)" in text


def test_an_english_letters_subject_names_the_offers_reference(data_dir: Path, engine: Engine):
    text = _text(data_dir, engine, f"{ENGLISH} Ref: 2026-000123", "en")

    assert "Subject: Data engineer (ref. 2026-000123)" in text


@pytest.mark.parametrize(
    "description",
    [None, "Nous cherchons un profil data, sans autre précision."],
    ids=["no-description", "no-reference"],
)  # fmt: skip
def test_a_letters_subject_without_a_reference_is_the_title_alone(
    data_dir: Path, engine: Engine, description: str | None
):
    text = _text(data_dir, engine, description, "fr")

    assert "Objet : Data engineer Madame, Monsieur," in text and "réf." not in text


@pytest.mark.parametrize(
    "description",
    ["Nous cherchons un profil. References available on request.",
     "Nous cherchons un profil. Des références sont demandées.",
     "Nous cherchons un profil. Reference: available."],
    ids=["references-available", "references-demandees", "reference-no-number"],
)  # fmt: skip
def test_a_description_saying_reference_without_one_adds_none(
    data_dir: Path, engine: Engine, description: str
):
    text = _text(data_dir, engine, description, "fr")

    assert "Objet : Data engineer Madame, Monsieur," in text and "réf." not in text


WORKDAY = "https://brightwave.wd3.myworkdayjobs.com/en-US/careers/job/Paris/Data-Engineer-Intern_REQ-20012345"


def test_a_workday_offers_subject_names_the_reference_in_its_url(data_dir: Path, engine: Engine):
    text = _text(data_dir, engine, "Nous cherchons un profil data.", "fr", WORKDAY)

    assert "Objet : Data engineer (réf. REQ-20012345)" in text


def test_the_reference_in_the_description_wins_over_the_workday_url(data_dir: Path, engine: Engine):
    text = _text(data_dir, engine, "Référence : BW-77", "fr", WORKDAY)

    assert "Objet : Data engineer (réf. BW-77)" in text and "20012345" not in text


@pytest.mark.parametrize(
    "url",
    ["https://jobs.lever.co/pivoine/0b0f1a52-6c1e-4c4d-8f0e-3f6f5f0a1b2c",
     "https://boards.greenhouse.io/pivoine/jobs/4012345",
     "https://jobs.example.org/job/Paris/Data-Engineer_REQ-20012345",
     "https://brightwave.wd3.myworkdayjobs.com/en-US/careers/job/Paris/Data-Engineer-Intern"],
    ids=["lever", "greenhouse", "not-workday-host", "workday-no-underscore"],
)  # fmt: skip
def test_an_offer_whose_url_gives_no_workday_reference_has_none_in_its_subject(
    data_dir: Path, engine: Engine, url: str
):
    text = _text(data_dir, engine, "Nous cherchons un profil data.", "fr", url)

    assert "Objet : Data engineer Madame, Monsieur," in text and "réf." not in text
