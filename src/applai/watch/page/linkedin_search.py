"""New offers on LinkedIn's public offers page, searched signed in to nothing.

The searches come from the profile: one per item of targets.linkedin_searches, around
targets.linkedin_place (without both: none). LinkedIn is asked once in EVERY at most, the same
search once in REREAD_AFTER, the one asked longest ago first, so one that keeps failing never
holds back the others. After a failure nothing is asked for REREAD_AFTER. The period asked covers
the time since the search was last read, the cards coming in no order of date.

When it runs, and what becomes of the offers and the failures, is applai.pipeline.linkedin_search.
"""

import re
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlencode

import httpx2
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.models import LOCAL_USER_ID, LinkedInRequest, LinkedInSearch  # gitleaks:allow (a class name)
from applai.profile import Profile
from applai.watch.wttj import Match

SOURCE = "search_linkedin"
EVERY, REREAD_AFTER = timedelta(minutes=20), timedelta(hours=1)
SHORTEST, LONGEST = timedelta(hours=2), timedelta(hours=24)  # the period asked
CATCH_UP = timedelta(hours=4)  # a longer period is a pause's: a page it fills is not a wide search
MAX_CARDS = 60  # LinkedIn's, for one page: at that many it may miss the newest offers
# Codes the page words. The first three end with the time, and make the next search wait.
REFUSED = "linkedin_search_refused"  # with the HTTP status
NOT_LOADED = "linkedin_search_not_loaded"
NO_LIST = "linkedin_search_no_list"  # a sign-in page, or a layout applAI does not know
FULL = "linkedin_search_full"  # read, with the search to split
ACCOUNT = "linkedin_search_account"  # why the candidate's account did not answer instead, a code
_BY_ACCOUNT = {  # a refusal, once the account answered instead
    REFUSED: "linkedin_search_refused_account",
    NO_LIST: "linkedin_search_no_list_account",
}
OFFER_URL = "https://www.linkedin.com/jobs/view/"
_PAGE = "https://www.linkedin.com/jobs/search"
_CARD = re.compile(r"urn:li:jobPosting:(\d+)")
_FIELDS = {  # the end of an element's class, and what it holds
    "search-card__title": "title",
    "search-card__subtitle": "company",
    "job-search-card__location": "location",
    "results-context-header__job-count": "count",  # how many offers the page says it has
}


class SearchError(Exception):
    """A search LinkedIn did not answer with its offers; its message is a code, without the time."""


def full(query: str) -> str:
    """The code of a search whose page is full."""
    return f"{FULL}:{query}"


def by_account(refusal: str) -> str:
    """The code of a refusal after which the candidate's account ran the search."""
    kind, _, detail = refusal.partition(":")
    return f"{_BY_ACCOUNT[kind]}:{detail}"


def queries(profile: Profile) -> list[str]:
    """The keywords of each search, in the profile's order; none without a place."""
    if not profile.targets.linkedin_place.strip():
        return []
    searches = (
        " OR ".join(f'"{phrase.replace('"', "").strip()}"' for phrase in phrases)
        for phrases in profile.targets.linkedin_searches
    )
    return list(dict.fromkeys(searches))


def without_gone(session: Session, errors: list[str], profile: Profile, user_id: int) -> list[str]:
    """The errors but the full pages of searches the profile no longer has, and the account's
    errors none of its searches holds any more."""
    mine = queries(profile)
    rows = select(LinkedInSearch.account_error).where(
        LinkedInSearch.user_id == user_id, LinkedInSearch.query.in_(mine)
    )
    held = {full(query) for query in mine} | set(session.scalars(rows))
    ends = (f"{FULL}:", f"{ACCOUNT}:")
    return [error for error in errors if not error.startswith(ends) or error in held]


def take_next(
    session: Session, profile: Profile, now: datetime, user_id: int
) -> tuple[str, str, bool] | None:
    """The search to read now, its URL and whether its period catches up a long pause (the first
    read, a night), kept as asked now, or none. Does not commit; the caller holds the write lock,
    so two runs never ask at once."""
    mine = select(LinkedInSearch).where(LinkedInSearch.user_id == user_id)
    rows = {row.query: row for row in session.scalars(mine)}
    for row in rows.values():
        failed = row.error is not None and row.error != full(row.query)
        if row.asked_at > now - (REREAD_AFTER if failed else EVERY):
            return None
    asked = {query: row.asked_at for query, row in rows.items()}
    due = [q for q in queries(profile) if asked.get(q, datetime.min) <= now - REREAD_AFTER]
    if not due:
        return None
    query = min(due, key=lambda q: asked.get(q, datetime.min))
    row = rows.get(query) or LinkedInSearch(user_id=user_id, query=query)
    row.asked_at = now
    session.add(row)
    period = min(max(now - row.read_at, SHORTEST), LONGEST) if row.read_at else LONGEST
    asks = {
        "keywords": query,
        "location": profile.targets.linkedin_place.strip(),
        "distance": 25,
        "f_TPR": f"r{int(period.total_seconds())}",
    }
    return query, f"{_PAGE}?{urlencode(asks)}", period > CATCH_UP


def get_signed_out(
    session: Session, http: httpx2.Client, url: str, now: datetime, offer_id: int | None = None
) -> httpx2.Response:
    """LinkedIn's answer to one request with no cookie: a redirect, its way to its sign-in page,
    is not followed. Commits session, with the request, made at now, answered or not."""
    request = http.build_request("GET", url)
    request.headers.pop("Cookie", None)  # the client keeps the cookies of the sites it reads
    kept = LinkedInRequest(user_id=LOCAL_USER_ID, offer_id=offer_id, asked_at=now)
    try:
        response = http.send(request, follow_redirects=False)
        kept.status = response.status_code
        return response
    finally:
        session.add(kept)
        session.commit()


def read_search(
    session: Session, http: httpx2.Client, url: str, now: datetime
) -> tuple[list[Match], bool]:
    """The offers of a search's page, and whether it is full; else SearchError."""
    try:
        response = get_signed_out(session, http, url, now)
    except httpx2.HTTPError:
        raise SearchError(NOT_LOADED) from None
    if response.is_redirect:
        raise SearchError(NO_LIST)
    if response.status_code != 200:
        raise SearchError(f"{REFUSED}:{response.status_code}")
    reader = _Reader()
    reader.feed(response.text)
    reader.close()
    matches = [card for card in reader.cards if card.title]
    if not matches and (reader.cards or not reader.says_empty()):
        raise SearchError(NO_LIST)
    return matches, len(reader.cards) >= MAX_CARDS


class _Reader(HTMLParser):
    """The page's cards, and what it says of how many offers it has."""

    def __init__(self) -> None:
        super().__init__()
        self.cards: list[Match] = []
        self.count, self._no_results = "", False
        self._field: tuple[str, str] | None = None  # the one being read, and its tag

    def says_empty(self) -> bool:
        """Whether it is LinkedIn's empty list: a count of 0, or without a count its
        « no-results » block, which alone proves nothing on a page that counts offers."""
        digits = re.sub(r"\D", "", self.count)
        return int(digits) == 0 if digits else self._no_results

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        if card := _CARD.fullmatch(attributes.get("data-entity-urn", "")):
            self.cards.append(Match(url=f"{OFFER_URL}{card[1]}"))
        for name in attributes.get("class", "").split():
            self._no_results |= name.startswith("no-results")
            field = next((f for end, f in _FIELDS.items() if name.endswith(end)), None)
            if field and (self.cards or field == "count"):
                self._field = (field, tag)

    def handle_endtag(self, tag: str) -> None:
        if self._field and self._field[1] == tag:
            self._field = None

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if self._field and text:
            name = self._field[0]
            into = self if name == "count" else self.cards[-1]
            setattr(into, name, f"{getattr(into, name) or ''} {text}".strip())
