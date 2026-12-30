"""New offers on eFinancialCareers, from its public results pages.

The site answers applAI's own requests with a captcha (HTTP 405), so the applAI extension reads
each search in the candidate's Chrome (applai.pipeline.scan_reads, ADR 0005): one per item of
targets.efinancialcareers_searches, around the first of targets.search_places.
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
_PERIOD = "filters.postedDate=SEVEN&pageSize=100"  # a week, on one page: the site's most relevant
_OFFER = re.compile(rf"{re.escape(_SITE)}/[^/?#]+\.id\d+")
_RESULT = "component-card-job-search"  # the « most viewed » cards beside the results lack it


def queries(profile: Profile) -> list[str]:
    """The URL of each search, which is also its name in ats_searches."""
    return [
        f"{_SITE}/jobs/{quote(search.strip(), safe='')}/in-{quote(place.strip())}?{_PERIOD}"
        for place in profile.targets.search_places[:1]
        for search in dict.fromkeys(profile.targets.efinancialcareers_searches)
    ]


def is_search(query: str) -> bool:
    return query.startswith(f"{_SITE}/jobs/")


class _Reader(HTMLParser):
    """The page's text and its result cards, by field."""

    def __init__(self) -> None:
        super().__init__()
        self.text: list[str] = []
        self.cards: list[dict[str, str]] = []
        self._card: dict[str, str] | None = None  # the open result
        self._fields: list[str] = []  # the one read, then those of the next spans
        self._skip = False  # in a script or a style

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        classes = attributes.get("class", "").split()
        self._skip = tag in {"script", "style"}
        if _RESULT in classes:
            self._card = {}
            self.cards.append(self._card)
        elif self._card is not None and "job-title" in classes:
            self._card["url"] = attributes.get("href", "")
        elif tag == "h3":
            self._fields = ["title"]
        elif "company" in classes:
            self._fields = ["company"]
        elif "location" in classes:
            self._fields = ["location", "contract"]

    def handle_endtag(self, tag: str) -> None:
        self._skip = False
        if tag == "efc-job-card":
            self._card = None
        elif tag in {"h3", "div"}:
            self._fields = []
        elif tag == "span" and "contract" in self._fields:
            self._fields.pop(0)

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        self.text.append(data)
        if self._card is not None and self._fields:
            self._card[self._fields[0]] = self._card.get(self._fields[0], "") + data


def read_results(html: str) -> list[Match] | None:
    """The offers of a results page, in its order; none when it is not one (BLOCKED)."""
    reader = _Reader()
    reader.feed(html)
    reader.close()
    found: list[Match] = []
    for card in reader.cards:
        fields = {name: " ".join(text.split()) for name, text in card.items() if text.strip()}
        url = _OFFER.match(urljoin(_SITE, fields.pop("url", "")))
        if url and "title" in fields:
            found.append(Match(url=url[0], **fields))
    return found if found or "aucune offre ne correspond" in fold(" ".join(reader.text)) else None
