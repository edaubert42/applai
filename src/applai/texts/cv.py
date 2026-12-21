"""The candidate's CV, rendered from cv/cv_{lang}.yaml in the data directory to a one-page A4 PDF.

The source is read by pdf/cv_source.py. The HTML comes from
templates/cv.html.j2 and Chromium (Playwright) prints it, in the font of templates/fonts (no font
of the machine is used). The checks that go with the PDF are
the page count, em or en dashes, the free space under the last line, and the lines the title line
takes (one, or it fails like a second page). No agent: code picks
the language and the contract of an offer (offer_language, offer_contract), this module renders.
"""

import atexit
import base64
import re
import threading
import unicodedata
from collections.abc import Callable, Collection, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal, cast

from jinja2 import Environment, PackageLoader
from playwright.sync_api import Browser, Playwright, sync_playwright

from applai.offers.contract import contracts_named
from applai.profile import Identity
from applai.text import reads_english
from applai.texts.pdf.cv_source import Change, CvError, CvSource, contract_intro, cv_source

CV_DIR = "cv"
PHOTO_FILE = "photo.jpg"
Lang = Literal["fr", "en"]

# Layout of the one-page CV.
_PAGE_MM = (210, 297)
_MARGINS_MM = (8, 13, 7, 13)  # top, right, bottom, left
_LAYOUT = {
    "fs": "9pt",
    "lh": "1.25",
    "gap": "0.7",
    "pm": " ".join(f"{margin}mm" for margin in _MARGINS_MM),
    "ps": "25mm",
    "edu1": True,
    "gh_inline": True,
}
_DASHES = (chr(0x2014), chr(0x2013))  # em and en dash
# Google Sans (OFL, templates/fonts): each subset with the unicode-range Google Fonts gives it.
_FONT_SUBSETS = {
    "latin": "U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, "
    "U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD",
    "latin-ext": "U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, "
    "U+0308, U+0329, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C4, "
    "U+2113, U+2C60-2C7F, U+A720-A7FF",
}
_NO_BREAK_SPACE = chr(0xA0)
_PX_PER_MM = 96 / 25.4


@dataclass(frozen=True)
class CvChecks:
    pages: int
    dashes: int  # em and en dashes (U+2014, U+2013) in the text
    free_mm: float  # under the last line; 0 when the CV has several pages
    title_lines: int = 1  # the title line's (title and contract suffix); 0 with no title line

    @property
    def problems(self) -> list[str]:
        found: list[str] = []
        if self.pages != 1:
            found.append(f"{self.pages} pages, expected 1")
        if self.title_lines > 1:
            found.append(f"the title line takes {self.title_lines} lines, expected 1")
        if self.dashes:
            found.append(f"{self.dashes} em or en dash found (U+2014, U+2013)")
        return found


@dataclass(frozen=True)
class RenderedCv:
    pdf: bytes
    checks: CvChecks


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
    return print_pdf(html)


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


_browser_lock = threading.Lock()
_browser_pool: ThreadPoolExecutor | None = None
_shared_playwright: Playwright | None = None
_shared_browser: Browser | None = None


def _close_on_worker() -> None:
    global _shared_playwright, _shared_browser
    browser, playwright = _shared_browser, _shared_playwright
    _shared_browser = _shared_playwright = None
    if browser is not None:
        with suppress(Exception):
            browser.close()
    if playwright is not None:
        with suppress(Exception):
            playwright.stop()


def _close_shared_browser() -> None:
    global _browser_pool
    with _browser_lock:
        pool, _browser_pool = _browser_pool, None
    if pool is not None:
        with suppress(Exception):
            pool.submit(_close_on_worker).result(timeout=5)
        pool.shutdown(wait=False)


atexit.register(_close_shared_browser)


def run_in_chromium[T](fn: Callable[[Browser], T]) -> T:
    """Run fn(browser) on a dedicated thread that reuses one Chromium process until exit.

    Keeps Playwright's internal event loop off the caller's thread so asyncio.run() (uvicorn)
    and background threads can share one browser safely.
    """
    global _browser_pool
    with _browser_lock:
        if _browser_pool is None:
            _browser_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="applai-chromium")
        pool = _browser_pool

    def _task() -> T:
        global _shared_playwright, _shared_browser
        if _shared_browser is None or not _shared_browser.is_connected():
            _close_on_worker()
            _shared_playwright = sync_playwright().start()
            _shared_browser = _shared_playwright.chromium.launch()
        return fn(_shared_browser)

    return pool.submit(_task).result()


@lru_cache(maxsize=1)
def _font_faces() -> str:
    """The @font-face rules of the font the CV and the letter are set in, its files inline."""
    fonts = files("applai") / "templates" / "fonts"
    rules: list[str] = []
    for subset, unicode_range in _FONT_SUBSETS.items():
        data = base64.b64encode((fonts / f"GoogleSans-{subset}.woff2").read_bytes())
        rules.append(
            '@font-face { font-family: "Google Sans"; font-weight: 400 700; '
            f'src: url("data:font/woff2;base64,{data.decode("ascii")}") format("woff2"); '
            f"unicode-range: {unicode_range}; }}"
        )
    return "\n".join(rules)


# The lines the CV's title line takes (templates/cv.html.j2), 0 in a page without one (a letter).
_TITLE_LINES = """(() => {
    const line = document.querySelector("header .headline");
    if (!line) return 0;
    const lineHeight = parseFloat(getComputedStyle(line).lineHeight);
    return Math.round(line.getBoundingClientRect().height / lineHeight);
})()"""


@lru_cache(maxsize=32)
def print_pdf(html: str, margins_mm: tuple[int, int, int, int] = _MARGINS_MM) -> RenderedCv:
    """The A4 PDF of html, whose @page has these margins (top, right, bottom, left), with checks."""
    width_mm = _PAGE_MM[0] - margins_mm[1] - margins_mm[3]
    height_mm = _PAGE_MM[1] - margins_mm[0] - margins_mm[2]

    def _render(browser: Browser) -> tuple[str, float, int, bytes]:
        page = browser.new_page()
        try:
            page.set_content(html)
            page.emulate_media(media="print")
            # What the PDF's content box is: the width inside the margins.
            page.add_style_tag(content=f"html {{ width: {width_mm}mm; }}")
            # The font decides where lines break: measure and print once it is loaded.
            page.add_style_tag(content=_font_faces())
            page.evaluate(
                "document.fonts.load('1em \"Google Sans\"').then(() => document.fonts.ready)"
            )
            text = page.inner_text("body")
            bottom_px: float = page.evaluate(
                "Math.max(...Array.from(document.body.children)"
                ".map(element => element.getBoundingClientRect().bottom))"
            )
            title_lines: int = page.evaluate(_TITLE_LINES)
            pdf = page.pdf(format="A4", print_background=True, prefer_css_page_size=True)
            return text, bottom_px, title_lines, pdf
        finally:
            page.close()

    text, bottom_px, title_lines, pdf = run_in_chromium(_render)
    pages = len(re.findall(rb"/Type\s*/Page\b", pdf))
    # The layout is measured whole, not page by page: where it breaks over several pages is
    # not known, and a CV of several pages fails anyway.
    free_mm = max(0.0, height_mm - bottom_px / _PX_PER_MM) if pages == 1 else 0.0
    dashes = sum(text.count(dash) for dash in _DASHES)
    return RenderedCv(pdf, CvChecks(pages, dashes, round(free_mm, 1), title_lines))
