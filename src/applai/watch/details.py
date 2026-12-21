"""The full text and the logo of each offer the first screening kept, read from its page.

describe_offers() reads the page of each offer applAI found that is still new; what a page says
is read by applai.watch.page.content. The description always comes from the page; the rest only
fills what the offer lacks, since screening judged the alert's location and contract. The offer
then moves new → described. A page that fails records its error on the offer, which stays new
and is read again on the next run.
A LesJeudis offer is closed when its API says its status is not active (the page is drawn by
script) and removed when it answers 404; its description still comes from the page.
An ATS offer whose page redirects to an address that is no offer (its company's list of offers,
after Google kept indexing a closed one) is closed too.
LinkedIn offers are left new: their reader is another one, through the candidate's LinkedIn MCP
server. So are those of EXTENSION_SITES, whose pages the applAI extension reads in the
candidate's Chrome.

The logo is the posting's, else the page's og:image, else the site's icon, downloaded once per
company into logos/ in the data directory; none found, the UI shows initials. A page of a job
board (on_board) gives no og:image or icon, and an image equal to another company's file is not
kept. A company's own site gives its icons before its og:image (site_logos, for apply.by_hand).
Every request
carries a generic User-Agent, never anything about the candidate.
"""

import json
import re
import threading
from collections.abc import Collection
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast
from urllib.parse import urljoin, urlsplit

import httpx2
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from applai.models import LOCAL_USER_ID, Offer, OfferOrigin, OfferState
from applai.orchestrator import Actor, move
from applai.text import slugify
from applai.watch.aside import CLOSED, set_aside
from applai.watch.ats import ats_offer, workday_brand, workday_company
from applai.watch.page.content import Details, is_consent_wall, page_images, read_page

LOGOS_DIR = "logos"
TIMEOUT = 20.0  # seconds
USER_AGENT = f"applAI/{version('applai')}"
MAX_LOGO_BYTES = 1_000_000
_LOGOS_LOCK = threading.Lock()  # a logo is looked for, then written, by one thread at a time
# Chrome reads them with its session: WTTJ's CloudFront answers 403 to every request of ours.
# Workday: HTTP 429; Workable: no text without script; HelloWork: Cloudflare's challenge, 403.
EXTENSION_SITES = ("jobteaser.com", "welcometothejungle.com", "google.com", "google.fr",
                   "myworkdayjobs.com", "workable.com", "hellowork.com")  # fmt: skip
# Sites whose og:image and favicon are theirs on every page, Google's consent page among them.
_BOARD_IMAGES = ("hellowork.com", "lesjeudis.com", "lever.co", "google.com", "google.fr")
MAX_PAGE_FAILURES = 2  # then the extension's offer is described by its alert (applai.api.browser)
ALERT_ONLY = "Full text not read; the job alert gives only: "  # then the alert's fields
# Raster images only: an SVG can hold scripts.
IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
                "image/webp": ".webp", "image/x-icon": ".ico",
                "image/vnd.microsoft.icon": ".ico"}  # fmt: skip
LESJEUDIS_API = "https://api.lesjeudis.com/api/v1/offers/"
_LESJEUDIS_OFFER = re.compile(r"/offers/([A-Za-z0-9_-]+)/?")


@dataclass
class Describing:
    described: int = 0
    errors: list[str] = field(default_factory=list[str])  # "offer <id>: error", one per offer


class PageError(Exception):
    """An offer's page that cannot be read."""


def watch_client(timeout: float = TIMEOUT) -> httpx2.Client:
    """The HTTP client the watch reads pages with."""
    return httpx2.Client(headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True)


def to_read(applied_statuses: Collection[str]) -> ColumnElement[bool]:
    """The offers the watch reads: applAI's, and the old workflow's whose Notion status is a
    to-do one, any status but those that say the candidate applied (notion.applied_statuses).
    An old workflow offer without a status is not read."""
    return or_(
        Offer.origin != OfferOrigin.OLD_WORKFLOW, Offer.notion_status.not_in(applied_statuses)
    )


def describe_offers(
    session: Session,
    data_dir: Path | str,
    http: httpx2.Client | None = None,
    user_id: int = LOCAL_USER_ID,
) -> Describing:
    """Describe every new offer applAI found, except LinkedIn's; commits after each one."""
    from applai.watch.unreadable import unread_statuses  # here: unreadable -> details

    describing = Describing()
    offers = session.scalars(
        select(Offer)
        .where(
            Offer.user_id == user_id,
            Offer.state == OfferState.NEW,
            to_read(unread_statuses(data_dir)),
        )
        .order_by(Offer.id)
    ).all()
    with nullcontext(http) if http else watch_client() as client:
        for offer in offers:
            if on_linkedin(offer.url) or read_by_extension(offer.url):
                continue
            offer_id = offer.id
            try:
                describe_offer(session, offer, Path(data_dir), client)
                describing.described += 1
            except PageError as error:
                describing.errors.append(f"offer {offer_id}: {error}")
            session.commit()
    return describing


def on_linkedin(url: str) -> bool:
    """Whether an offer is LinkedIn's, which this module leaves to its own reader."""
    host = (urlsplit(url).hostname or "").rstrip(".").lower()
    return host == "linkedin.com" or host.endswith(".linkedin.com")


def on_jobteaser(url: str) -> bool:
    """Whether an offer is JobTeaser's, whose pages the extension reads (EXTENSION_SITES)."""
    host = (urlsplit(url).hostname or "").rstrip(".").lower()
    return host == "jobteaser.com" or host.endswith(".jobteaser.com")


def on_board(url: str) -> bool:
    """Whether a page is one whose og:image and icons are a job board's or Google's, not the
    company's."""
    host = (urlsplit(url).hostname or "").rstrip(".").lower()
    return any(host == site or host.endswith(f".{site}") for site in _BOARD_IMAGES)


def read_by_extension(url: str) -> bool:
    """Whether an offer's page is read by the applAI extension, not over HTTP (api.browser)."""
    host = (urlsplit(url).hostname or "").rstrip(".").lower()
    return any(host == site or host.endswith(f".{site}") for site in EXTENSION_SITES)


def describe_from_alert(session: Session, offer: Offer) -> None:
    """Describe an offer from its alert fields and move it to described, without committing."""
    fields = (offer.title, offer.company, offer.location, offer.contract)
    offer.description = ALERT_ONLY + "; ".join(filter(None, fields)) + "."
    move(session, offer, OfferState.DESCRIBED, Actor.WATCH)


def describe_offer(
    session: Session, offer: Offer, data_dir: Path, http: httpx2.Client,
    html: str | None = None, url: str | None = None, refuse_sign_in: bool = False,
) -> None:  # fmt: skip
    """Read the offer's page (or url, or html when given) and move it to described.

    Else record why not on the offer and raise PageError. Logos are downloaded with http.
    Writes in the caller's session and does not commit.
    """
    target = url or offer.url
    try:
        base, details = _read(http, target) if html is None else _parse(target, html)
        if refuse_sign_in and details.sign_in:  # only a by-hand URL: a scan's pages stay as read
            raise PageError("a sign-in page, not the offer")
    except PageError as error:
        offer.detail_error = str(error)
        offer.detail_failed_at = datetime.now(UTC).replace(tzinfo=None)
        raise
    offer.description = details.description
    details = replace(details, company=details.company and workday_brand(target, details.company))
    if details.title and offer.title in ("", offer.url):
        offer.title = details.title
    for name in ("company", "location", "address", "contract", "salary", "work_mode",
                 "years_required"):  # fmt: skip
        # is not None: 0 years is a value; in (None, ""): an alert may give an empty company.
        if getattr(details, name) is not None and getattr(offer, name) in (None, ""):
            setattr(offer, name, getattr(details, name))
    offer.company = offer.company or workday_company(target)  # when the page names none
    # A job board's og:image and icons are the board's, not the company's.
    site = () if on_board(base) else (*details.page_logos, "/favicon.ico")
    candidates = [urljoin(base, url) for url in (*details.logos, *site)]
    offer.logo = download_logo(http, offer.company, candidates, data_dir / LOGOS_DIR)
    offer.detail_error, offer.page_failures = None, 0
    if details.closed:  # a closed offer never reaches Triage
        set_aside(session, offer, CLOSED)
    else:
        move(session, offer, OfferState.DESCRIBED, Actor.WATCH)


def page_answered(status: int) -> str:
    """The error of a page that answered an HTTP error status."""
    return f"the page answered HTTP {status}"


def offer_removed(error: str | None) -> bool:
    """Whether a page's error says the site took the offer down (HTTP 404 or 410)."""
    return error in (page_answered(404), page_answered(410))


def read_details(http: httpx2.Client, url: str) -> Details:
    """What the page at url says, or PageError; the caller's offer is not touched."""
    return _read(http, url)[1]


def read_description(http: httpx2.Client, url: str) -> str:
    """The text of the page at url, or PageError; the caller's offer is not touched."""
    return read_details(http, url).description


def lesjeudis_api_url(url: str) -> str | None:
    """The API address of a LesJeudis offer's page, else None.

    The form's URL and whether the offer is closed are read there: the page's HTML, drawn by
    script, has neither.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").lower()
    offer = _LESJEUDIS_OFFER.fullmatch(parts.path)
    if not (host == "lesjeudis.com" or host.endswith(".lesjeudis.com")) or offer is None:
        return None
    return LESJEUDIS_API + offer[1]


def lesjeudis_offer(body: str) -> dict[str, Any]:
    """A LesJeudis API's answer: a JSON object with a status, else PageError."""
    try:
        answer: Any = json.loads(body)
    except ValueError:
        answer = None
    offer = cast(dict[str, Any], answer) if isinstance(answer, dict) else {}
    if not isinstance(offer.get("status"), str):
        raise PageError("the offer's API gave no status")
    return offer


def _read(http: httpx2.Client, url: str) -> tuple[str, Details]:
    api = lesjeudis_api_url(url)
    offer = lesjeudis_offer(_fetch(http, api).text) if api else None
    response = _fetch(http, url)
    base, details = _parse(str(response.url), response.text)
    # Google keeps indexing an ATS offer its company closed: its address then redirects to the
    # company's list of offers, which is no offer.
    if (offer is not None and offer["status"] != "active") or (
        ats_offer(url) and not ats_offer(base)
    ):
        details = replace(details, closed=True)
    return base, details


def _fetch(http: httpx2.Client, url: str) -> httpx2.Response:
    try:
        response = http.get(url)
        response.raise_for_status()
    except httpx2.HTTPStatusError as error:
        raise PageError(page_answered(error.response.status_code)) from None
    except httpx2.TimeoutException:
        raise PageError("the page did not answer in time") from None
    except httpx2.HTTPError as error:  # a message may hold the URL, which may hold a token
        raise PageError(f"the page could not be read: {type(error).__name__}") from None
    return response


def _parse(url: str, html: str) -> tuple[str, Details]:
    details = read_page(html)
    if not details.description:
        raise PageError("the page has no text")
    if is_consent_wall(details.description):
        raise PageError("Google's consent page, not the offer")
    return url, details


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
    stem = slugify(company)
    cached = sorted(logos.glob(f"{stem}.*")) if stem else []
    return cached[0].name if cached else None
