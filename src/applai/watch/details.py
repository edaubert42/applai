"""The full text and the logo of each offer the first screening kept, read from its page.

describe_offers() reads the page of each offer applAI found that is still new: its JobPosting
JSON-LD when it has one, else its main text. The description always comes from the page: its
main text when that holds the JSON-LD's description and more (a posting often stops before the
profile and the key facts), else the JSON-LD's. The rest only fills what the offer lacks, since
screening judged the alert's location and contract: from the JSON-LD, the work mode (remote
only: schema.org has no hybrid), the years required (monthsOfExperience ÷ 12, rounded down)
and the salary (baseSalary, else estimatedSalary). The offer then moves new → described. A page
that fails records its error on the offer, which stays new and is read again on the next run.
A LesJeudis offer is closed when its API says its status is not active (the page is drawn by
script) and removed when it answers 404; its description still comes from the page.
An ATS offer whose page redirects to an address that is no offer (its company's list of offers,
after Google kept indexing a closed one) is closed too.
LinkedIn offers are left new: their reader is another one, through the candidate's LinkedIn MCP
server. So are those of EXTENSION_SITES, whose pages the applAI extension reads in the
candidate's Chrome, and those whose https page answered 403, which it reads in a tab (read_in_tab).

The logo is the posting's, else the page's og:image, else the site's icon, downloaded once per
company into logos/ in the data directory; none found, the UI shows initials. A page of a job
board (on_board) gives no og:image or icon, and an image equal to another company's file is not
kept. A company's own site gives its icons before its og:image (site_logos, for apply.by_hand).
Every request
carries a generic User-Agent, never anything about the candidate.
"""

import json
import math
import re
import threading
from collections.abc import Collection, Iterator
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast
from urllib.parse import urljoin, urlsplit

import httpx2
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from applai.models import LOCAL_USER_ID, Offer, OfferOrigin, OfferState
from applai.orchestrator import Actor, move
from applai.text import fold, slugify
from applai.watch.aside import CLOSED, REMOTE, set_aside
from applai.watch.ats import ats_offer, workday_brand, workday_company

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
# How Google's consent page opens, in lowercase, in the languages of the candidate's alerts.
_CONSENT_WALLS = ("before you continue to google", "avant d'accéder à google",
                  "avant de continuer sur google")  # fmt: skip
_RIGHT_QUOTE = "\N{RIGHT SINGLE QUOTATION MARK}"
LESJEUDIS_API = "https://api.lesjeudis.com/api/v1/offers/"
_LESJEUDIS_OFFER = re.compile(r"/offers/([A-Za-z0-9_-]+)/?")
# What a page says when it no longer takes applications, folded (applai.text.fold).
_CLOSED_MARKERS = tuple(
    fold(marker)
    for marker in ("n'accepte plus de candidatures", "no longer accepting applications",
                   "offre expirée", "cette offre a expiré", "offre pourvue",
                   "cette offre d'emploi n'est plus disponible",  # Workable's
                   "les candidatures ne sont pas acceptées pour le moment",  # LinkedIn's
                   "les candidatures ne sont plus acceptées")  # LinkedIn's too
)  # fmt: skip
_SKIPPED = {"head", "script", "style", "noscript", "template", "svg", "nav", "header", "footer"}
_BLOCKS = {"br", "p", "div", "li", "tr", "section", "article", "main", "blockquote", "pre",
           "h1", "h2", "h3", "h4", "h5", "h6"}  # fmt: skip


@dataclass(frozen=True)
class Details:
    """What a page says about its offer; logos and page_logos are candidate URLs, best first, as
    written: the posting's own logo, and the page's og:image and icons, which are the site's."""

    description: str
    title: str | None = None  # the posting's, else og:title, else the page's <title>
    company: str | None = None
    location: str | None = None
    address: str | None = None  # the street, postal code and city of a place that gives a street
    contract: str | None = None
    salary: str | None = None
    work_mode: str | None = None  # only remote: schema.org has no hybrid
    years_required: int | None = None
    logos: tuple[str, ...] = ()
    page_logos: tuple[str, ...] = ()
    closed: bool = False  # the posting ended (validThrough) or the page says it is closed
    sign_in: bool = False  # no posting, and a password field outside header, nav and footer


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


def read_in_tab(offer: Offer) -> bool:
    """Whether the extension reads an offer's page in a tab of the candidate's Chrome, whatever
    its host: its https page answered HTTP 403 to applAI, a bot filter that serves Chrome. The
    extension's own sites and LinkedIn keep their readers."""
    url = offer.url
    return (
        offer.detail_error == page_answered(403)
        and url.lower().startswith("https://")
        and not (on_linkedin(url) or read_by_extension(url))
    )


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


def read_page(html: str) -> Details:
    """What an offer's page says: from its JobPosting JSON-LD, else from its main text."""
    page = _Page.of(html)
    posting = next((item for block in page.json_ld for item in _postings(_json(block))), None)
    title = page.og_title or " ".join(page.title.split()) or None
    if posting is None:
        text = page.text()
        return Details(
            text,
            title=title,
            page_logos=(*page.og_images, *page.icons),
            closed=_closed(text, None),
            sign_in=page.password,
        )
    organization = posting.get("hiringOrganization")
    logo = json_at(organization, "logo")
    location_type = posting.get("jobLocationType")
    return Details(
        _description(page.text(), _Page.of(str(posting.get("description") or "")).text()),
        title=_string(posting.get("title")) or title,
        company=_string(json_at(organization, "name")) or _string(organization),
        location="; ".join(filter(None, map(_place, _list(posting.get("jobLocation"))))) or None,
        address=next(filter(None, map(_address, _list(posting.get("jobLocation")))), None),
        contract=", ".join(_strings(posting.get("employmentType"))) or None,
        salary=_salary(posting.get("baseSalary")) or _salary(posting.get("estimatedSalary")),
        work_mode=REMOTE if "TELECOMMUTE" in map(str.upper, _strings(location_type)) else None,
        years_required=_years(posting.get("experienceRequirements")),
        logos=tuple(_strings(json_at(logo, "url") or logo)),
        page_logos=(*page.og_images, *page.icons),
        closed=_closed(page.text(), posting.get("validThrough")),
    )


def _closed(text: str, valid_through: Any) -> bool:
    """Whether a posting's validThrough is before today (UTC), or its page text says it closed."""
    ended = _string(valid_through)
    try:
        if ended and date.fromisoformat(ended[:10]) < datetime.now(UTC).date():
            return True
    except ValueError:
        pass  # not a date: the text still tells
    folded = f" {fold(text.replace(_RIGHT_QUOTE, "'"))} "
    return any(f" {marker} " in folded for marker in _CLOSED_MARKERS)


def _description(page: str, posting: str) -> str:
    """The page's text when it holds the posting's description and more, else the posting's.

    A posting's description often stops before the profile and the key facts the page shows;
    a page drawn by script has no such text, and the posting is all there is.
    """
    squeezed = " ".join(page.split())
    return page if posting and " ".join(posting.split()) in squeezed else posting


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


def is_consent_wall(text: str) -> bool:
    """Whether text is Google's consent page, which a request without cookies gets."""
    text = text.replace(_RIGHT_QUOTE, "'").lower()
    return any(opening in text for opening in _CONSENT_WALLS)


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
    base, page = f"{parts.scheme}://{parts.netloc}/", _Page()
    try:
        response = http.get(base)
        if response.is_success:
            base, page = str(response.url), _Page.of(response.text)
    except httpx2.HTTPError:
        pass  # the fixed paths may still answer
    found = (*page.icons, "/apple-touch-icon.png", "/favicon.ico", *page.og_images)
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


class _Page(HTMLParser):
    """A page's JSON-LD blocks, its og:image and icon links, its title, og:title's first, and
    its text, main's apart."""

    def __init__(self) -> None:
        super().__init__()
        self.json_ld: list[str] = []
        self.og_images: list[str] = []
        self.icons: list[str] = []
        self.og_title = ""
        self.title = ""  # the <title> tag's text
        self.password = False  # a password field outside the skipped tags: a sign-in page
        self._all: list[str] = []
        self._main: list[str] = []
        self._skipped = self._in_main = 0
        self._in_json = self._in_title = False

    @classmethod
    def of(cls, html: str) -> "_Page":
        page = cls()
        page.feed(html)
        page.close()
        return page

    def text(self) -> str:
        """The main element's text if it has any, else the page's; one line per block."""
        chunks = self._main if "".join(self._main).strip() else self._all
        lines = "".join(chunks).split("\n")
        return "\n".join(" ".join(line.split()) for line in lines if line.strip())

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "script" and values.get("type", "").lower() == "application/ld+json":
            self._in_json = True
            self.json_ld.append("")
        elif tag == "meta" and "og:image" in (values.get("property"), values.get("name")):
            self.og_images += filter(None, [values.get("content")])
        elif tag == "meta" and "og:title" in (values.get("property"), values.get("name")):
            self.og_title = self.og_title or " ".join(values.get("content", "").split())
        elif tag == "link" and "icon" in values.get("rel", "").lower().split():
            self.icons += filter(None, [values.get("href")])
        elif tag == "input" and values.get("type", "").lower() == "password":
            self.password = self.password or not self._skipped
        # The first one only: an <svg> of the page has its own titles.
        self._in_title = self._in_title or (tag == "title" and not self.title.strip())
        self._skipped += tag in _SKIPPED
        self._in_main += tag == "main"
        self._break(tag)

    def handle_endtag(self, tag: str) -> None:
        self._in_json = self._in_json and tag != "script"
        self._in_title = self._in_title and tag != "title"
        self._skipped = max(0, self._skipped - (tag in _SKIPPED))
        self._in_main = max(0, self._in_main - (tag == "main"))
        self._break(tag)

    def handle_data(self, data: str) -> None:
        if self._in_json:
            self.json_ld[-1] += data
        elif self._in_title:
            self.title += data
        elif not self._skipped:
            self._all.append(data)
            if self._in_main:
                self._main.append(data)

    def _break(self, tag: str) -> None:
        if tag in _BLOCKS:
            self._all.append("\n")
            self._main.append("\n")


def _json(block: str) -> Any:
    try:
        return json.loads(block)
    except json.JSONDecodeError:
        return None


def _postings(data: Any) -> Iterator[dict[str, Any]]:
    for item in _list(data):
        if isinstance(item, list):
            yield from _postings(item)
        elif isinstance(item, dict):
            if "JobPosting" in _strings(json_at(item, "@type")):
                yield cast(dict[str, Any], item)
            yield from _postings(json_at(item, "@graph") or [])


def _place(place: Any) -> str | None:
    address = json_at(place, "address")
    if isinstance(address, dict):
        parts = [json_at(address, "addressLocality"), json_at(address, "postalCode")]
        return " ".join(_strings(parts)) or None
    return _string(address or place)


def _address(place: Any) -> str | None:
    """A place's street, postal code and city, when its address gives a street; else None."""
    address = json_at(place, "address")
    if not (street := _string(json_at(address, "streetAddress"))):
        return None
    city = " ".join(_strings([json_at(address, "postalCode"), json_at(address, "addressLocality")]))
    return ", ".join(filter(None, [street, city]))


def _salary(salary: Any) -> str | None:
    """A baseSalary as text: its amount or range, its currency, its unit."""
    value = json_at(salary, "value")
    bounds = _strings([json_at(value, "minValue"), json_at(value, "maxValue")])
    amount = "-".join(bounds) or _string(json_at(value, "value")) or _string(value)
    if not amount:
        return _string(salary)
    text = " ".join(_strings([amount, json_at(salary, "currency")]))
    unit = _string(json_at(value, "unitText"))
    return f"{text} per {unit.lower()}" if unit else text


def _years(requirements: Any) -> int | None:
    """The years an experienceRequirements asks: its monthsOfExperience ÷ 12, rounded down."""
    for requirement in _list(requirements):
        try:
            months = float(_string(json_at(requirement, "monthsOfExperience")) or "nan")
        except ValueError:
            continue
        if math.isfinite(months) and months >= 0:
            return int(months // 12)
    return None


def json_at(value: Any, *keys: str) -> Any:
    """The value at keys in nested JSON objects; None where one is missing."""
    for key in keys:
        value = cast(dict[str, Any], value).get(key) if isinstance(value, dict) else None
    return value


def _list(value: Any) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else [value]


def _strings(value: Any) -> list[str]:
    return [text for item in _list(value) if (text := _string(item))]


def _string(value: Any) -> str | None:
    """A JSON-LD value as text, when it is a string or a number."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    return str(value).strip() or None
