"""The candidate's CV, rendered from cv/cv_{lang}.yaml in the data directory to a one-page A4 PDF.

The source is read by pdf/cv_source.py. The HTML comes from templates/cv.html.j2 and
pdf/printing.py prints it and checks it. No agent: code picks the language and the contract of an
offer (offer_language, offer_contract), this module renders.
"""

import base64
import re
import unicodedata
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Any, Literal, cast

from jinja2 import Environment, PackageLoader

from applai.offers.contract import contracts_named
from applai.profile import Identity
from applai.text import reads_english
from applai.texts.pdf.cv_source import Change, CvError, CvSource, contract_intro, cv_source
from applai.texts.pdf.printing import RenderedCv, print_pdf

CV_DIR = "cv"
PHOTO_FILE = "photo.jpg"
Lang = Literal["fr", "en"]

# Layout of the one-page CV.
_MARGINS_MM = (8, 13, 7, 13)  # top, right, bottom, left
_LAYOUT = {
    "fs": "9pt",
    "lh": "1.25",
    "gap": "0.82",  # factor on the spaces between sections and entries
    "bg": "0.5mm",  # space between two bullets
    "pm": " ".join(f"{margin}mm" for margin in _MARGINS_MM),
    "ps": "25mm",
    "edu1": True,
    "gh_inline": True,
}
_NO_BREAK_SPACE = chr(0xA0)
_NAME_SEPARATORS = f"[ '{chr(0x2019)}]"  # a space, an apostrophe, a typographic one


def cv_name(identity: Identity, prefix: str = "CV") -> str:
    """CV_<first>_<last>.pdf, or another prefix's: accents removed, spaces and apostrophes
    turned into hyphens."""
    parts: list[str] = []
    for name in (identity.first_name, identity.last_name):
        hyphenated = re.sub(_NAME_SEPARATORS, "-", name)
        ascii_name = unicodedata.normalize("NFKD", hyphenated).encode("ascii", "ignore").decode()
        parts.append(re.sub(r"[^A-Za-z0-9-]", "", ascii_name))
    return f"{prefix}_{parts[0]}_{parts[1]}.pdf"


def offer_language(
    title: str, description: str | None, sources: Collection[Lang], chosen: str | None = None
) -> Lang:
    """fr or en, by the common words of the offer's text; a tie or no text gives fr. chosen,
    the language the candidate chose in the extension (copilot, ADR 0014), wins over the text.

    Only a language the profile has a source for: with one source, that one.
    """
    if chosen in sources:
        return cast(Lang, chosen)
    found: Lang = "en" if reads_english(f"{title} {description or ''}") else "fr"
    if found in sources:
        return found
    return "fr" if "fr" in sources else "en"


def offer_contract(
    title: str, contract: str | None, headlines: Collection[str], targets: Sequence[str],
    description: str | None = None,
) -> str:  # fmt: skip
    """The offer's contract in the profile's words: the offer's own, then its title's, then its
    description's (when it names only one).

    Unknown or without a headline: the first of targets that has one. CvError when none does.
    """
    for found in contracts_named(title, contract, description):
        if found in headlines:
            return found
    for target in targets:
        if target in headlines:
            return target
    raise CvError("the CV source has no headline for any of the profile's target contracts")


# What follows a title on the CV's title line, by contract and language; none for a permanent job.
HEADLINE_SUFFIXES: dict[tuple[str, str], str] = {
    ("internship", "fr"): " · Stage 6 mois",
    ("internship", "en"): " · 6-month internship",
    ("apprenticeship", "fr"): " · Alternance 12 mois",
    ("apprenticeship", "en"): " · 12-month apprenticeship",
}


def render_cv(
    data_dir: Path | str, lang: Lang, contract: str, photo: bool = False,
    source_file: Path | str | None = None, headline: str | None = None,
    changes: Sequence[Change] = (),
) -> RenderedCv:  # fmt: skip
    """The PDF of the CV in lang for contract, with a photo or not, and its checks.

    The source is cv/cv_{lang}.yaml, or source_file (a path inside data_dir) when given. A
    tailored CV is a copy of it with the changes and the headline, followed by the contract's
    suffix (HEADLINE_SUFFIXES), in place of the contract's.
    """
    directory = Path(data_dir) / CV_DIR
    path = Path(data_dir) / source_file if source_file else directory / f"cv_{lang}.yaml"
    source = cv_source(path, contract, changes)
    if headline:
        headline += HEADLINE_SUFFIXES.get((contract, lang), "")
        source = source.model_copy(update={"headlines": {**source.headlines, contract: headline}})
    photo_uri = None
    if photo:
        photo_file = directory / PHOTO_FILE
        if not photo_file.is_file():
            raise CvError(f"{photo_file}: the photo is not a file")
        encoded = base64.b64encode(photo_file.read_bytes()).decode("ascii")
        photo_uri = f"data:image/jpeg;base64,{encoded}"
    html = _html(source, lang, contract, photo_uri)
    return print_pdf(html, _MARGINS_MM)


def _html(source: CvSource, lang: Lang, contract: str, photo_uri: str | None) -> str:
    data = _typography(source.model_dump(), lang)
    contact, links = source.contact, source.links
    contacts = [
        {"kind": "email", "href": f"mailto:{contact.email}", "text": contact.email},
        {"kind": "phone", "href": f"tel:{re.sub(r'[^+0-9]', '', contact.phone)}",
         "text": contact.phone},
    ]  # fmt: skip
    if links.linkedin:
        contacts.append({"kind": "link", "href": links.linkedin, "text": _shown(links.linkedin)})
    github = {"href": links.github, "text": _shown(links.github)} if links.github else None
    langcert = [*data["langcert"], *([data["interests"]] if data["interests"] else [])]
    summary = contract_intro(data, contract)
    environment = Environment(loader=PackageLoader("applai"), autoescape=True)
    return environment.get_template("cv.html.j2").render(
        **_LAYOUT,
        lang=lang,
        photo=photo_uri,
        name=data["name"],
        headline=data["headlines"][contract],
        location=data["contact"]["city"],
        contacts=contacts,
        github=github,
        summary=_bound_last_sentence(summary),
        titles=data["titles"],
        skills=data["skills"],
        langcert=langcert,
        experience=[_with_place(entry, "company") for entry in data["experience"]],
        projects=data["projects"],
        education=[_with_place(entry, "school") for entry in data["education"]],
    )


def _shown(url: str) -> str:
    return re.sub(r"^https?://(www\.)?|/$", "", url)


def _with_place(entry: dict[str, Any], key: str) -> dict[str, Any]:
    """The entry with its "Name, Place" key split into the name and `loc`."""
    name, _, place = cast(str, entry[key]).rpartition(", ")
    return {**entry, key: name, "loc": place} if name else {**entry, "loc": ""}


def _bound_last_sentence(summary: str) -> str:
    """The summary with no line break inside its last sentence, when it has several."""
    *before, last = re.split(r"(?<=[.!?])\s+", summary.strip())
    if not before:
        return summary
    return " ".join([*before, last.replace(" ", _NO_BREAK_SPACE)])


# French sets a no-break space before ":", ";" and "%". Not in "https://" or "10:30".
_BEFORE_PUNCTUATION = re.compile(r"(?<=\S)[ \xa0]?(:(?![/\d])|;|%)")


def _typography(value: Any, lang: Lang) -> Any:
    if isinstance(value, str):
        return _BEFORE_PUNCTUATION.sub(_NO_BREAK_SPACE + r"\1", value) if lang == "fr" else value
    if isinstance(value, dict):
        return {key: _typography(item, lang) for key, item in cast(dict[str, Any], value).items()}
    if isinstance(value, (list, tuple)):
        return [_typography(item, lang) for item in cast(list[Any], value)]
    return value
