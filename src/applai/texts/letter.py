"""The cover letter as a one-page A4 PDF, laid out as a letter with the CV's font and colour.

templates/letter.html.j2 and Chromium (texts.cv.print_pdf) render it: the candidate's name and
contact details, place and date in the offer's language, the company as recipient, with the
offer's street address under its name when the page gave one, the subject
with the offer's title without its gender marker and its reference if it gives one, then the
checked letter as it is (greeting, paragraphs, sign-off, name).
"""

import re
from datetime import date

from jinja2 import Environment, PackageLoader

from applai.profile import Identity
from applai.texts.cv import Lang, RenderedCv, print_pdf
from applai.texts.cv_tailoring import without_gender_marker

_MARGINS_MM = (20, 22, 20, 22)  # top, right, bottom, left
_MONTHS = {
    "fr": ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
           "octobre", "novembre", "décembre"),
    "en": ("January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"),
}  # fmt: skip
_SUBJECT = {"fr": "Objet :", "en": "Subject:"}
_REF = {"fr": "réf.", "en": "ref."}
# « réf. », « ref », « référence », « reference », then the reference: letters, digits and dashes
# with a digit at least, so « references available » names none.
_REFERENCE = re.compile(
    r"\b(?:réf(?:érence)?|ref(?:erence)?)\b\.?\s*:?\s*([A-Za-z0-9-]*\d[A-Za-z0-9-]*)", re.IGNORECASE
)


def offer_reference(description: str | None) -> str | None:
    """The reference the offer's description gives after « réf. », « référence »... (the first)."""
    found = _REFERENCE.search(description or "")
    return found.group(1).strip("-") if found else None


def letter_subject(title: str, lang: Lang, description: str | None = None) -> str:
    """The subject line: the offer's title in the masculine form, without H/F or (e), then
    « (réf. …) » when the offer's description gives a reference."""
    subject = f"{_SUBJECT[lang]} {without_gender_marker(title)}"
    reference = offer_reference(description)
    return f"{subject} ({_REF[lang]} {reference})" if reference else subject


def render_letter(
    identity: Identity, company: str, title: str, description: str | None, text: str, lang: Lang,
    day: date, address: str | None = None,
) -> RenderedCv:  # fmt: skip
    """The PDF of the letter text (paragraphs split by a blank line) written on day, for the
    offer titled title, whose description may give a reference, at address when it has one."""
    first = "1er" if lang == "fr" and day.day == 1 else str(day.day)
    date_text = f"{first} {_MONTHS[lang][day.month - 1]} {day.year}"
    paragraphs = [block for block in text.strip().split("\n\n") if block.strip()]
    environment = Environment(loader=PackageLoader("applai"), autoescape=True)
    html = environment.get_template("letter.html.j2").render(
        lang=lang,
        margins=" ".join(f"{margin}mm" for margin in _MARGINS_MM),
        name=f"{identity.first_name} {identity.last_name}",
        email=identity.email,
        phone=identity.phone,
        city=identity.city,
        place_date=f"{identity.city}, {'le ' if lang == 'fr' else ''}{date_text}",
        company=company,
        address=address,
        subject=letter_subject(title, lang, description),
        paragraphs=paragraphs,
    )
    return print_pdf(html, _MARGINS_MM)
