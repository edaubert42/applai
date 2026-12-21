"""The profile of a CV in a PDF, for a single-file field asking for the CV and the letter."""

import io
from pathlib import Path

import pytest
from demo_profile import write_profile_without_cv_sources
from pypdf import PdfWriter

COMBINED_NAME = "CV_Lettre_de_motivation_Jeanne_Dupont.pdf"

CV_PAGES, CV_SIZE = 2, 100  # the fictional CV: two square pages, the letter's page is A4


def cv_pdf() -> bytes:
    writer = PdfWriter()
    for _ in range(CV_PAGES):
        writer.add_blank_page(width=CV_SIZE, height=CV_SIZE)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.fixture(autouse=True)
def profile(tmp_path: Path) -> None:
    """The fictional candidate's profile, with a CV to attach."""
    write_profile_without_cv_sources(tmp_path)
    with (tmp_path / "profile.yaml").open("a") as written:
        written.write("cv: cv.pdf\n")
    (tmp_path / "cv.pdf").write_bytes(cv_pdf())
