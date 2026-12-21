"""The cover letter as a one-page A4 PDF, laid out as a letter with the CV's font and colour.

templates/letter.html.j2 and Chromium (texts.pdf.printing.print_pdf) render it. The header
follows the CV's: the candidate's name, city and country, phone and e-mail, then their LinkedIn
and GitHub when the profile's base answers give them. Then place and date in the offer's
language, the company as recipient, with the offer's street address under its name when the
page gave one, the subject with the offer's title without its gender marker and its reference
if it gives one, then the checked letter (greeting, paragraphs, sign-off, name), justified. The
name ending the sign-off stands a line below it, and a French letter keeps « : ; ! ? % »,
guillemets and the digits of 9 000 on their word's line.
"""

import re
from datetime import date
from urllib.parse import urlsplit

from jinja2 import Environment, PackageLoader

from applai.profile import Profile
from applai.text import without_gender_marker
from applai.texts.cv import Lang
from applai.texts.pdf.printing import RenderedCv, print_pdf

_MARGINS_MM = (20, 22, 20, 22)  # top, right, bottom, left
_MONTHS = {
    "fr": ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
           "octobre", "novembre", "décembre"),
    "en": ("January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"),
}  # fmt: skip
_LINKS = ("linkedin", "github")  # base answers shown under the contact details
# a space French typography makes unbreakable: before « : ; ! ? » % », after « and in 9 000
_FRENCH_SPACE = re.compile(r" (?=[:;!?»%])|(?<=«) |(?<=\d) (?=\d{3}\b)")
_SUBJECT = {"fr": "Objet :", "en": "Subject:"}
_REF = {"fr": "réf.", "en": "ref."}
# « réf. », « ref », « référence », « reference », then the reference: letters, digits and dashes
# with a digit at least, so « references available » names none.
_REFERENCE = re.compile(
    r"\b(?:réf(?:érence)?|ref(?:erence)?)\b\.?\s*:?\s*([A-Za-z0-9-]*\d[A-Za-z0-9-]*)", re.IGNORECASE
)


def offer_reference(description: str | None, url: str | None = None) -> str | None:
    """The reference the offer's description gives after « réf. », « référence »... (the first),
    else a Workday offer's URL gives: the end of its last path segment, after its last « _ »,
    when that holds a digit (« …/Data-Engineer-Intern_REQ-20012345 » names REQ-20012345)."""
    found = _REFERENCE.search(description or "")
    if found:
        return found.group(1).strip("-")
    link = urlsplit(url or "")
    if not (link.hostname or "").endswith(".myworkdayjobs.com"):  # hostname is lower-cased
        return None
    last = link.path.rstrip("/").rpartition("/")[2]
    reference = last.rpartition("_")[2] if "_" in last else ""
    return reference if any(char.isdigit() for char in reference) else None


def letter_subject(
    title: str, lang: Lang, description: str | None = None, url: str | None = None
) -> str:
    """The subject line: the offer's title in the masculine form, without H/F or (e), then
    « (réf. …) » when the offer's description or, for a Workday offer, its url gives a reference."""
    subject = f"{_SUBJECT[lang]} {without_gender_marker(title)}"
    reference = offer_reference(description, url)
    return f"{subject} ({_REF[lang]} {reference})" if reference else subject


def render_letter(
    profile: Profile, company: str, title: str, description: str | None, text: str, lang: Lang,
    day: date, address: str | None = None, url: str | None = None,
) -> RenderedCv:  # fmt: skip
    """The PDF of the letter text (paragraphs split by a blank line) written on day, for the
    offer titled title, whose description or url may give a reference, at address when it has
    one."""
    identity = profile.identity
    name = f"{identity.first_name} {identity.last_name}"
    first = "1er" if lang == "fr" and day.day == 1 else str(day.day)
    date_text = f"{first} {_MONTHS[lang][day.month - 1]} {day.year}"
    paragraphs = [block.strip() for block in text.strip().split("\n\n") if block.strip()]
    signature = None
    if paragraphs and (lines := paragraphs[-1].splitlines())[-1].strip() == name and len(lines) > 1:
        paragraphs[-1], signature = "\n".join(lines[:-1]), name
    if lang == "fr":
        paragraphs = [_FRENCH_SPACE.sub("\u00a0", block) for block in paragraphs]
    links = [answer.en.removeprefix("https://").removeprefix("www.")
             for key in _LINKS if (answer := profile.base_answers.get(key))]  # fmt: skip
    environment = Environment(loader=PackageLoader("applai"), autoescape=True)
    html = environment.get_template("letter.html.j2").render(
        lang=lang,
        margins=" ".join(f"{margin}mm" for margin in _MARGINS_MM),
        name=name,
        email=identity.email,
        phone=identity.phone,
        place=", ".join(filter(None, (identity.city, identity.country))),
        links=links,
        place_date=f"{identity.city}, {'le ' if lang == 'fr' else ''}{date_text}",
        company=company,
        address=address,
        subject=letter_subject(title, lang, description, url),
        paragraphs=paragraphs,
        signature=signature,
    )
    return print_pdf(html, _MARGINS_MM)
