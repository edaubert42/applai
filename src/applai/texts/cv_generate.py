"""A CV made on demand from Settings, outside any application: the candidate's title, contract,
language and photo choice. The headline is the title and the contract's suffix (render_cv); the
intro is the contract's (texts.pdf.cv_source.contract_intro). Nothing is stored: the PDF is
returned, named as the CV attached to an application."""

from pathlib import Path
from typing import Literal

from applai.headline import headline_problem
from applai.profile import Profile, cv_source_file
from applai.texts.cv import Lang, cv_name, render_cv
from applai.texts.pdf.cv_source import CvError

Contract = Literal["permanent", "internship", "apprenticeship"]


class TitleRefused(Exception):
    """A title the headline rules refuse; the message says which."""


def generate_cv(
    data_dir: Path, profile: Profile, title: str, contract: Contract, lang: Lang, photo: bool
) -> tuple[bytes, str]:
    """The PDF of the CV and its file name. TitleRefused for a title the headline rules refuse
    (or whose title line takes two lines), CvError for a source that cannot be rendered or a CV
    that fails its checks."""
    title = title.strip()
    if problem := headline_problem(title, ""):
        raise TitleRefused(f"The title {problem}.")
    source = cv_source_file(data_dir, profile, lang)
    rendered = render_cv(data_dir, lang, contract, photo, source, title)
    if rendered.checks.title_lines > 1:  # the title is the cause, and another one helps
        raise TitleRefused(
            f"The title takes {rendered.checks.title_lines} lines on the CV: shorten it."
        )
    if rendered.checks.problems:
        raise CvError("The CV fails its checks: " + "; ".join(rendered.checks.problems))
    return rendered.pdf, cv_name(profile.identity)
