"""An offer's public LinkedIn page, read signed in to nothing (applai.pipeline.linkedin_round), and
the header that opens the text the MCP server gives (applai.watch.linkedin)."""

from datetime import datetime

import httpx2
from sqlalchemy.orm import Session

from applai.models import Offer
from applai.watch.details import PageError, page_answered
from applai.watch.match.offer import linkedin_job_id
from applai.watch.page.content import linkedin_text, read_page
from applai.watch.page.linkedin_search import get_signed_out


def read_offer(session: Session, http: httpx2.Client, offer: Offer, now: datetime) -> str:
    """The HTML of the offer's page, which gives its text or says it is closed; else PageError: an
    HTTP error, a sign-in page, a page without the text. A redirect is followed once, to the same
    offer's address only: a removed offer's leads to other offers. Commits each request, at now."""
    offer_id, url = offer.id, offer.url
    try:
        response = get_signed_out(session, http, url, now, offer_id)
        moved = str(response.next_request.url) if response.next_request else ""
        if moved and linkedin_job_id(moved) == linkedin_job_id(url):
            response = get_signed_out(session, http, moved, now, offer_id)
    except httpx2.HTTPError as error:
        raise PageError(f"the page could not be read: {type(error).__name__}") from None
    if response.status_code != 200:
        raise PageError(page_answered(response.status_code))
    if not (linkedin_text(response.text) or read_page(response.text).closed):
        raise PageError("the page has no text")
    return response.text


def fill_header(offer: Offer, description: str) -> None:
    """Fill missing title, company and location from LinkedIn's opening header, when present."""
    company, title, location = _header(description)
    if title and offer.title in ("", offer.url):
        offer.title = title
    if company and not offer.company:
        offer.company = company
    if location and not offer.location:
        offer.location = location


def _header(description: str) -> tuple[str | None, str | None, str | None]:
    """Company, title and location from LinkedIn's job_posting text: company, title, then a
    third line holding "<location> · <age> · <applicants>". Without that middle-dot line
    (an error page or plain text), returns all None."""
    lines = [" ".join(line.split()) for line in description.splitlines() if line.strip()]
    if len(lines) < 3 or "·" not in lines[2]:
        return None, None, None
    location = lines[2].split("·", 1)[0].strip() or None
    return lines[0], lines[1], location
