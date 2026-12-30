"""New offers on eFinancialCareers, from its public results pages.

The site answers applAI's own requests with a captcha (HTTP 405), so the applAI extension reads
each search in the candidate's Chrome, signed in to nothing, in the round of the Google searches
(applai.pipeline.scan_reads, ADR 0005). The searches come from the profile: one per item of
targets.efinancialcareers_searches, as typed in the site's box, around the first of
targets.search_places (without both: none); the site itself looks 40 km around it. A page that
is not its results (the captcha, a layout applAI does not know) is BLOCKED.
"""

import re
from html.parser import HTMLParser
from urllib.parse import quote, urljoin

from applai.profile import Profile
from applai.text import fold
from applai.watch.wttj import Match

SOURCE = "search_efinancialcareers"
BLOCKED = "efinancialcareers_blocked"  # recorded on the scan
_SITE = "https://www.efinancialcareers.fr"
_SEARCHES = f"{_SITE}/jobs/"
_PERIOD = "filters.postedDate=SEVEN&pageSize=100"  # a week, on one page: the site's most relevant
_OFFER = re.compile(rf"{re.escape(_SITE)}/[^/?#]+\.id\d+")
_RESULT = "component-card-job-search"  # the « most viewed » cards beside the results lack it
_NO_MATCH = "aucune offre ne correspond"


def queries(profile: Profile) -> list[str]:
    """The URL of each search, which is also its name in ats_searches."""
    places = profile.targets.search_places
    searches = dict.fromkeys(profile.targets.efinancialcareers_searches)
    return [
        f"{_SEARCHES}{quote(search.strip(), safe='')}/in-{quote(place.strip())}?{_PERIOD}"
        for place in places[:1]
        for search in searches
    ]


def is_search(query: str) -> bool:
    return query.startswith(_SEARCHES)


class _Reader(HTMLParser):
    """The page's text and its result cards, each with the texts of its fields."""

    def __init__(self) -> None:
        super().__init__()
        self.text: list[str] = []
        self.cards: list[dict[str, str]] = []
        self._card: dict[str, str] | None = None  # the open result
        self._field: str | None = None  # the field the text read belongs to
        self._spans: list[str] = []  # the fields of the location's next spans
        self._skip = False  # in a script or a style: the site's scripts hold its sentences

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        classes = attributes.get("class", "").split()
        if tag in {"script", "style"}:
            self._skip = True
        elif tag == "efc-job-card":
            self._card = None
        elif _RESULT in classes:
            self._card = {}
            self.cards.append(self._card)
        elif self._card is None:
            return
        elif tag == "a" and "job-title" in classes:
            self._card["url"] = attributes.get("href", "")
        elif tag == "h3":
            self._field = "title"
        elif tag == "div" and "company" in classes:
            self._field = "company"
        elif tag == "div" and "location" in classes:
            self._spans = ["location", "contract"]
        elif tag == "span" and self._spans:
            self._field = self._spans.pop(0)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self._skip = False
        if tag in {"h3", "div", "span"}:
            self._field = None
        if tag == "div":
            self._spans = []

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if self._skip or not text:
            return
        self.text.append(text)
        if self._card is not None and self._field:
            self._card[self._field] = f"{self._card.get(self._field, '')} {text}".strip()


def read_results(html: str) -> list[Match] | None:
    """The offers of a results page, in its order; none when it is not one (BLOCKED)."""
    reader = _Reader()
    reader.feed(html)
    reader.close()
    found = [match for card in reader.cards if (match := _offer(card)) is not None]
    return found if found or _NO_MATCH in fold(" ".join(reader.text)) else None


def _offer(card: dict[str, str]) -> Match | None:
    """The offer of a card, or none: with no title, or a link that is not an offer's."""
    url = _OFFER.match(urljoin(_SITE, card.pop("url", "")))
    return Match(url=url[0], **card) if url and card.get("title") else None
