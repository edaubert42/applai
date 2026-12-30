"""A company's logo, found and kept once, in logos/ of the data directory.

offer_logo() gives an offer's: the posting's, else the page's og:image, else the site's icon,
downloaded once per company; none found, the UI shows initials. A page of a job board (on_board)
gives no og:image or icon, and an image equal to another company's file is not kept. A company's
own site gives its icons before its og:image (site_logos, for apply.by_hand).
"""

import threading
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx2

from applai.text import slugify
from applai.watch.page.content import Details, page_images

LOGOS_DIR = "logos"
MAX_LOGO_BYTES = 1_000_000
_LOGOS_LOCK = threading.Lock()  # a logo is looked for, then written, by one thread at a time
# Sites whose og:image and favicon are theirs on every page, Google's consent page among them.
_BOARD_IMAGES = (
    "efinancialcareers.fr",
    "efinancialcareers.com",
    "hellowork.com",
    "lesjeudis.com",
    "lever.co",
    "google.com",
    "google.fr",
    "linkedin.com",
)
# Raster images only: an SVG can hold scripts.
IMAGE_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
}


def offer_logo(
    http: httpx2.Client, company: str, url: str, details: Details, logos: Path
) -> str | None:
    """The company's logo file in logos, for an offer whose page at url says details: the
    posting's logos, then, off a job board, the page's og:images, icons and /favicon.ico.
    No url (no page was read): only the company's logo already kept."""
    # A job board's og:image and icons are the board's, not the company's.
    site = () if not url or _on_board(url) else (*details.page_logos, "/favicon.ico")
    candidates = [urljoin(url, found) for found in (*details.logos, *site)]
    return download_logo(http, company, candidates, logos)


def _on_board(url: str) -> bool:
    """Whether a page is one whose og:image and icons are a job board's or Google's, not the
    company's."""
    host = (urlsplit(url).hostname or "").rstrip(".").lower()
    return any(host == site or host.endswith(f".{site}") for site in _BOARD_IMAGES)


def download_logo(
    http: httpx2.Client, company: str, candidates: list[str], logos: Path
) -> str | None:
    """The company's logo file in logos, downloaded from the first candidate that is one."""
    stem = slugify(company)
    if not stem:
        return None
    if cached := cached_logo(company, logos):
        return cached
    for url in dict.fromkeys(candidates):
        try:
            response = http.get(url)
        except (httpx2.HTTPError, httpx2.InvalidURL):  # InvalidURL: a page's broken link
            continue
        kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if response.is_success and (kept := keep_logo(company, kind, response.content, logos)):
            return kept
    return None


def keep_logo(company: str, kind: str, content: bytes, logos: Path) -> str | None:
    """The company's logo file in logos: the one already there, else content written as one when
    it is a raster image of at most MAX_LOGO_BYTES that no other company's file holds. Two
    overlapping calls never replace each other's file."""
    stem = slugify(company)
    if not (stem and kind in IMAGE_TYPES and 0 < len(content) <= MAX_LOGO_BYTES):
        return None
    with _LOGOS_LOCK:
        if cached := cached_logo(company, logos):
            return cached
        if _another_companys(logos, stem, content):
            return None  # an image shared by companies is the site's, not a company's
        logos.mkdir(parents=True, exist_ok=True)
        (logos / f"{stem}{IMAGE_TYPES[kind]}").write_bytes(content)
        return f"{stem}{IMAGE_TYPES[kind]}"


def _another_companys(logos: Path, stem: str, content: bytes) -> bool:
    """Whether a file of logos, not stem's, holds exactly these bytes."""
    return any(
        file.stem != stem and file.stat().st_size == len(content) and file.read_bytes() == content
        for file in logos.glob("*")
        if file.is_file()
    )


def site_logos(http: httpx2.Client, site: str) -> list[str]:
    """The logo URLs to try on a company's site, its icons before its og:image, often a banner:
    its home page's icon links, /apple-touch-icon.png, /favicon.ico, then its og:image. A home
    page that cannot be read leaves the two fixed paths."""
    parts = urlsplit(site)
    base, icons, og_images = f"{parts.scheme}://{parts.netloc}/", [], []
    try:
        response = http.get(base)
        if response.is_success:
            base, (icons, og_images) = str(response.url), page_images(response.text)
    except httpx2.HTTPError:
        pass  # the fixed paths may still answer
    found = (*icons, "/apple-touch-icon.png", "/favicon.ico", *og_images)
    return [joined for url in found if (joined := _joined(base, url))]


def _joined(base: str, url: str) -> str | None:
    """url read from base's page, none when malformed (urljoin raises on a broken IPv6 host)."""
    try:
        return urljoin(base, url)
    except ValueError:
        return None


def cached_logo(company: str, logos: Path) -> str | None:
    """The company's logo file already in logos, if any."""
    return kept_logos(logos).get(slugify(company))


def kept_logos(logos: Path) -> dict[str, str]:
    """The logo file of each company in logos, by its slug, in one read of the folder."""
    found: dict[str, str] = {}
    for name in sorted(file.name for file in logos.glob("[a-z0-9]*.*")):
        found.setdefault(name.partition(".")[0], name)
    return found
