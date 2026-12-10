"""A CV made on demand from Settings, outside any application: the candidate's title, contract,
language and photo choice. The headline is the title and the contract's suffix; the intro is the
contract's (applai.texts.cv.contract_intro). Nothing is stored: the PDF is returned, named as the CV
attached to an application."""

from pathlib import Path
from typing import Literal

from applai.form.filling import cv_name
from applai.profile import Profile, cv_source_file
from applai.texts.cv import CvError, Lang, render_cv
from applai.texts.cv_tailoring import headline_problem

Contract = Literal["permanent", "internship", "apprenticeship"]

# What follows the title on the headline, by contract and language; none for a permanent job.
_SUFFIXES: dict[tuple[Contract, Lang], str] = {
    ("internship", "fr"): " · Stage de 6 mois",
    ("internship", "en"): " · 6-month internship",
    ("apprenticeship", "fr"): " · Alternance de 12 mois",
    ("apprenticeship", "en"): " · 12-month apprenticeship",
}


class TitleRefused(Exception):
    """A title the headline rules refuse; the message says which."""


def generate_cv(
    data_dir: Path, profile: Profile, title: str, contract: Contract, lang: Lang, photo: bool
) -> tuple[bytes, str]:
    """The PDF of the CV and its file name. TitleRefused for a title the headline rules refuse
    (nothing is rendered), CvError for a source that cannot be rendered or a CV that fails its
    checks."""
    title = title.strip()
    if problem := headline_problem(title, ""):
        raise TitleRefused(f"The title {problem}.")
    source = cv_source_file(data_dir, profile, lang)
    headline = title + _SUFFIXES.get((contract, lang), "")
    rendered = render_cv(data_dir, lang, contract, photo, source, headline)
    if rendered.checks.problems:
        raise CvError("The CV fails its checks: " + "; ".join(rendered.checks.problems))
    return rendered.pdf, cv_name(profile.identity)
