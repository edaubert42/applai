"""A short link that lands on a site the extension reads: the scan hands the offer to the
extension at the landing URL, since the site refuses applAI's HTTP read (a redirector such as
easyapply.jobs/r/…, then Welcome to the Jungle)."""

from typing import Any, cast

import httpx2
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from applai.models import Offer
from applai.watch.aside import DUPLICATE, set_aside
from applai.watch.details import read_by_extension


class Landed(Exception):
    """An offer's URL redirected to a page the extension reads; url is where it landed."""

    def __init__(self, url: str) -> None:
        self.url = url
        super().__init__(url)


class _Landing:
    """A client whose GET of the offer's own URL raises Landed, whatever the landing page
    answered; its other requests (the logos) pass as they are."""

    def __init__(self, http: httpx2.Client, url: str) -> None:
        self._http, self._url = http, url

    def __getattr__(self, name: str) -> Any:
        return getattr(self._http, name)

    def get(self, url: str, **options: Any) -> httpx2.Response:
        response = self._http.get(url, **options)
        if url == self._url and read_by_extension(str(response.url)):
            raise Landed(str(response.url))
        return response


def watching_landing(http: httpx2.Client, url: str) -> httpx2.Client:
    """http, but reading url raises Landed when it lands on a page the extension reads."""
    return cast(httpx2.Client, _Landing(http, url))


def hand_over(session: Session, offer: Offer, url: str) -> None:
    """Give the offer the landing url, to be read by the extension; set it aside as a duplicate
    when the candidate has an offer at that URL already. Does not commit."""
    try:
        with session.begin_nested():
            offer.url = url
            session.flush()
    except IntegrityError:
        set_aside(session, offer, DUPLICATE)
    offer.detail_error = None  # an earlier refusal no longer counts as a read error
