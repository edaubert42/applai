"""The full text and the logo of each offer the first screening kept, read from its page.

describe_offers() reads the page of each offer applAI found that is still new; what a page says
is read by applai.watch.page.content. The description comes from the page; the rest only
fills what the offer lacks, since screening judged the alert's location and contract. The offer
then moves new → described. A page that fails records its error on the offer, which stays new
and is read again on the next run.
When the page of an offer on an ATS of applai.watch.page.ats_api has no JobPosting, that API is
asked too (read_whole): the longer text is the description, and the API's alone when the page
fails (but not removed) or has no text. The place and work mode the API states are read in the
same answer. An API that fails records why on the offer.
A LesJeudis offer is closed when its API says its status is not active (the page is drawn by
script) and removed when it answers 404; its description still comes from the page.
An ATS offer whose page redirects to an address that is no offer (its company's list of offers,
after Google kept indexing a closed one) is closed too.
LinkedIn offers are left new: their reader is another one, through the candidate's LinkedIn MCP
server. So are those of EXTENSION_SITES, whose pages the applAI extension reads in the
candidate's Chrome.

The logo is found and kept by applai.watch.page.logos. Every request carries a generic
User-Agent, never anything about the candidate.
"""

import json
import re
from collections.abc import Collection
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import httpx2
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from applai.models import LOCAL_USER_ID, Offer, OfferOrigin, OfferState
from applai.models.base import utc_now
from applai.orchestrator import Actor, move
from applai.watch.aside import CLOSED, set_aside
from applai.watch.ats import ats_offer, workday_brand, workday_company
from applai.watch.page.ats_api import AtsApi, ats_api
from applai.watch.page.content import Details, is_consent_wall, read_page
from applai.watch.page.logos import LOGOS_DIR, offer_logo

TIMEOUT = 20.0  # seconds
USER_AGENT = f"applAI/{version('applai')}"
# Chrome reads them with its session: WTTJ's CloudFront answers 403 to every request of ours.
# Workday: HTTP 429; Workable: no text without script; HelloWork: Cloudflare's challenge, 403;
# eFinancialCareers: AWS's captcha, HTTP 405.
EXTENSION_SITES = ("jobteaser.com", "welcometothejungle.com", "google.com", "google.fr",
                   "myworkdayjobs.com", "workable.com", "hellowork.com",
                   "efinancialcareers.fr", "efinancialcareers.com")  # fmt: skip
MAX_PAGE_FAILURES = 2  # then the extension's offer is described by its alert (applai.api.browser)
ALERT_ONLY = "Full text not read; the job alert gives only: "  # then the alert's fields
LESJEUDIS_API = "https://api.lesjeudis.com/api/v1/offers/"
_LESJEUDIS_OFFER = re.compile(r"/offers/([A-Za-z0-9_-]+)/?")
_ATS_API = "the offer's API"
_NO_STATUS = f"{_ATS_API} gave no status"  # LesJeudis's API, read with its page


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
        base, details, api_error = read_whole(http, target, html)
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
    offer.logo = offer_logo(http, offer.company, base, details, data_dir / LOGOS_DIR)
    offer.page_failures = 0
    if details.closed:  # a closed offer never reaches Triage
        set_aside(session, offer, CLOSED)
    else:
        move(session, offer, OfferState.DESCRIBED, Actor.WATCH)
    record_read(offer, api_error)  # after the move: its source shows an error newer than the read


def record_read(offer: Offer, api_error: str | None) -> None:
    """After a page read: keep why the ATS's API did not give the text, or clear the last error."""
    offer.detail_error = api_error
    if api_error:
        offer.detail_failed_at = utc_now()


def page_answered(status: int, what: str = "the page") -> str:
    """The error of a page (or what else) that answered an HTTP error status."""
    return f"{what} answered HTTP {status}"


def offer_removed(error: str | None) -> bool:
    """Whether a page's error says the site took the offer down (HTTP 404 or 410)."""
    return error in (page_answered(404), page_answered(410))


def api_failed(error: str | None) -> bool:
    """Whether an ATS's API did not give the ad: a page read without asking it keeps the error."""
    return error is not None and error.startswith(_ATS_API) and error != _NO_STATUS


def read_details(http: httpx2.Client, url: str) -> Details:
    """What the page at url says, or PageError; the caller's offer is not touched."""
    return _read(http, url)[1]


def read_whole(
    http: httpx2.Client, url: str, html: str | None = None
) -> tuple[str, Details, str | None]:
    """The page at url, or html when given, with the text of its ATS's API when the page lacks it.

    Gives the page's address (empty when it gave nothing), what it says, and why the API did not
    give the text. PageError, the page's, when neither gives any.
    """
    api = ats_api(url)
    try:
        base, details = _read(http, url) if html is None else _parse(url, html)
    except PageError as error:
        if api is None or offer_removed(str(error)):
            raise
        try:
            return "", _from_api(http, api), None
        except PageError:
            raise error from None
    if api is None or details.posting or details.closed:
        return base, details, None
    try:
        found = _from_api(http, api)
    except PageError as error:
        return base, details, str(error)
    longer = max(details.description, found.description, key=len)
    # A page with no posting names no place or work mode: they are the API's.
    place = {"location": found.location, "work_mode": found.work_mode}
    return base, replace(details, description=longer, **place), None


def _from_api(http: httpx2.Client, api: AtsApi) -> Details:
    """What its ATS's API says of the offer, else PageError saying why it gave no text."""
    body = _fetch(http, api.url, _ATS_API).text
    try:
        found = api.read(body)
    except ValueError:
        raise PageError(f"{_ATS_API} gave no JSON") from None
    if not found.description:
        raise PageError(f"{_ATS_API} gave no text")
    return found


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
        raise PageError(_NO_STATUS)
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


def _fetch(http: httpx2.Client, url: str, what: str = "the page") -> httpx2.Response:
    try:
        response = http.get(url)
        response.raise_for_status()
    except httpx2.HTTPStatusError as error:
        raise PageError(page_answered(error.response.status_code, what)) from None
    except httpx2.TimeoutException:
        raise PageError(f"{what} did not answer in time") from None
    except httpx2.HTTPError as error:  # a message may hold the URL, which may hold a token
        raise PageError(f"{what} could not be read: {type(error).__name__}") from None
    return response


def _parse(url: str, html: str) -> tuple[str, Details]:
    return url, read_html(html)


def read_html(html: str) -> Details:
    """What an offer's page says, or PageError when it is not the offer: no text, or Google's
    consent page."""
    details = read_page(html)
    if not details.description:
        raise PageError("the page has no text")
    if is_consent_wall(details.description):
        raise PageError("Google's consent page, not the offer")
    return details
