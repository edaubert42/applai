"""An offer's public LinkedIn page, read signed in to nothing (applai.pipeline.linkedin_round)."""

import httpx2

from applai.watch.details import PageError, page_answered
from applai.watch.match.offer import linkedin_job_id
from applai.watch.page.content import linkedin_text, read_page
from applai.watch.page.linkedin_search import get_signed_out


def read_offer(http: httpx2.Client, url: str) -> str:
    """The HTML of the page of the offer at url, which gives its text or says it is closed; else
    PageError: an HTTP error, a sign-in page, a page without the text. A redirect is followed once,
    to the same offer's address only: a removed offer's leads to other offers."""
    try:
        response = get_signed_out(http, url)
        moved = str(response.next_request.url) if response.next_request else ""
        if moved and linkedin_job_id(moved) == linkedin_job_id(url):
            response = get_signed_out(http, moved)
    except httpx2.HTTPError as error:
        raise PageError(f"the page could not be read: {type(error).__name__}") from None
    if response.status_code != 200:
        raise PageError(page_answered(response.status_code))
    if not (linkedin_text(response.text) or read_page(response.text).closed):
        raise PageError("the page has no text")
    return response.text
