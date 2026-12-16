"""The candidate's matches on Welcome to the Jungle, which replaced its job alerts.

The matches page shows only when signed in, 10 cards a page. Once per scan the applAI extension
reads it in an inactive tab of the candidate's Chrome, page after page, then the matches the
candidate opened or saved, which leave the new ones (applai.form.browser); each
card not known yet (same URL, or applai.watch.mail.same_offer) becomes a new offer with source
alert_wttj. Its classes are hashed: a card is read by data-testid only.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from applai.models import LOCAL_USER_ID, Offer
from applai.watch.alerts import VOID_TAGS
from applai.watch.ats import workday_offer
from applai.watch.mail import known_offers, same_offer

SITE = "https://www.welcometothejungle.com"
MAX_PAGES = 20  # read in one scan
SOURCE = "alert_wttj"
SIGNED_OUT, NO_CARD, NOT_READ = "wttj_signed_out", "wttj_no_card", "wttj_not_read"
_SIGNED_OUT = "Parlez-nous de vous"  # the landing shown instead of the matches
_CARD = re.compile(r"job-card-\d+")
_NEXT = "job-list-pagination-arrow-next"
_EMPTY = "job-list-empty-state"  # no match published in the period read
_TAGS = {"job-card-tag-contract-type": "contract", "job-card-tag-location": "location"}


LISTS = ("", "/seen", "/saved")  # new matches, then those opened, then those saved
# Published in the last 3 days: fewer pages; a scan missed for a day loses none.
PAGE = re.compile(
    rf"{re.escape(SITE)}/fr/jobs-matches(|/seen|/saved)\?published_since=last_3d&page=(\d+)"
)


def page_url(number: int, kind: str = "") -> str:
    return f"{SITE}/fr/jobs-matches{kind}?published_since=last_3d&page={number}"


def next_page(url: str, has_next: bool) -> str | None:
    """The page after url, a PAGE: the next of its list, else the first of the next list."""
    found = PAGE.fullmatch(url)
    assert found, url  # checked where the extension posts it
    kind, number = found[1], int(found[2])
    if has_next:
        return page_url(number + 1, kind)
    following = LISTS.index(kind) + 1
    return page_url(1, LISTS[following]) if following < len(LISTS) else None


@dataclass
class Match:
    url: str = ""
    title: str = ""
    company: str = ""
    location: str | None = None
    contract: str | None = None


@dataclass
class MatchesPage:
    matches: list[Match] = field(default_factory=list[Match])
    has_next: bool = False  # the pager's next button is enabled
    signed_out: bool = False
    empty: bool = False  # the page says no match: not an error


class _Reader(HTMLParser):
    """A card's title is its first offer link, its company the <p> after it."""

    def __init__(self) -> None:
        super().__init__()
        self.page = MatchesPage()
        self._depth = 0  # elements open in the current card, the card included
        self._field: tuple[str, int] | None = None  # the Match field read, at what depth

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        testid = attributes.get("data-testid", "")
        # The opened and saved lists prefix both: "seen-job-list-…", "saved-job-list-…".
        if testid.endswith(_NEXT):
            self.page.has_next = "disabled" not in attributes
        self.page.empty |= testid.endswith(_EMPTY)
        if tag in VOID_TAGS or not (self._depth or _CARD.fullmatch(testid)):
            return
        if not self._depth:
            self.page.matches.append(Match())
        self._depth += 1
        match, href = self.page.matches[-1], attributes.get("href", "")
        name = None
        if tag == "a" and "/jobs/" in href and not match.url:
            name, match.url = "title", SITE + urlsplit(href).path
        elif tag == "p" and match.url and not match.company:
            name = "company"
        elif testid in _TAGS and getattr(match, _TAGS[testid]) is None:
            name = _TAGS[testid]
        if name and self._field is None:
            self._field = (name, self._depth)

    def handle_endtag(self, tag: str) -> None:
        if not self._depth or tag in VOID_TAGS:
            return
        if self._field and self._field[1] == self._depth:
            self._field = None
        self._depth -= 1

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        self.page.signed_out |= _SIGNED_OUT in text
        if self._field and text:
            match, name = self.page.matches[-1], self._field[0]
            setattr(match, name, f"{getattr(match, name) or ''} {text}".strip())


def read_matches(html: str) -> MatchesPage:
    """The cards of a matches page with an offer link and a title, in the page's order."""
    reader = _Reader()
    reader.feed(html)
    reader.close()
    page = reader.page
    page.matches = [m for m in page.matches if m.url and m.title]
    page.signed_out = page.signed_out and not page.matches
    return page


def add_matches(
    session: Session,
    matches: list[Match],
    now: datetime,
    user_id: int = LOCAL_USER_ID,
    source: str = SOURCE,
) -> list[int]:
    """Record as new offers the matches not known yet, from source; their ids. Does not commit."""
    known = known_offers(session, user_id)
    added: list[Offer] = []
    for match in matches:
        keys = {match.url, same_offer(match.company, match.title), workday_offer(match.url)}
        keys -= {None}
        if keys & known:
            continue
        known |= keys
        added.append(Offer(user_id=user_id, url=match.url, title=match.title,
                           company=match.company, location=match.location,
                           contract=match.contract, source=source, received_at=now))  # fmt: skip
    session.add_all(added)
    session.flush()
    return [offer.id for offer in added]
