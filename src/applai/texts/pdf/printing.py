"""An HTML page printed to an A4 PDF, with the checks that go with it (the CV and the letter).

Chromium (Playwright) prints it, in the font of templates/fonts (no font of the machine is used).
The checks are the page count, em or en dashes, the free space under the last line, and the lines
the title line takes (one, or it fails like a second page). print_pdf(html, margins_mm) prints and
checks; run_in_chromium(fn) runs fn on the one Chromium the process shares.
"""

import atexit
import base64
import re
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files

from playwright.sync_api import Browser, Playwright, sync_playwright

_PAGE_MM = (210, 297)
_DASHES = (chr(0x2014), chr(0x2013))  # em and en dash
# Google Sans (OFL, templates/fonts): each subset with the unicode-range Google Fonts gives it.
_FONT_SUBSETS = {
    "latin": "U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, "
    "U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD",
    "latin-ext": "U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, "
    "U+0308, U+0329, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C4, "
    "U+2113, U+2C60-2C7F, U+A720-A7FF",
}
_PX_PER_MM = 96 / 25.4


@dataclass(frozen=True)
class CvChecks:
    pages: int
    dashes: int  # em and en dashes (U+2014, U+2013) in the text
    free_mm: float  # under the last line; 0 when the CV has several pages
    title_lines: int = 1  # the title line's (title and contract suffix); 0 with no title line

    @property
    def problems(self) -> list[str]:
        return [english for _, english in self._failed()]

    @property
    def codes(self) -> list[str]:
        """problems as message codes, which the screens word in the candidate's language."""
        return [code for code, _ in self._failed()]

    def _failed(self) -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = []
        if self.pages != 1:
            found.append((f"cv_pages:{self.pages}", f"{self.pages} pages, expected 1"))
        if self.title_lines > 1:
            english = f"the title line takes {self.title_lines} lines, expected 1"
            found.append((f"cv_title_lines:{self.title_lines}", english))
        if self.dashes:
            english = f"{self.dashes} em or en dash found (U+2014, U+2013)"
            found.append((f"cv_dashes:{self.dashes}", english))
        return found


@dataclass(frozen=True)
class RenderedCv:
    pdf: bytes
    checks: CvChecks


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
def print_pdf(html: str, margins_mm: tuple[int, int, int, int]) -> RenderedCv:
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
