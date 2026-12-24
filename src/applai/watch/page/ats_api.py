"""The public API of an ATS that gives an offer's text, for a page that does not.

ats_api(url) gives the API's address of an offer on one of these ATS, and how to read its answer.
"""

import html
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from applai.watch.ats import ats_offer
from applai.watch.page.content import html_text, json_at


def _lever(job: Any) -> list[Any]:
    lists = json_at(job, "lists")
    items = cast(list[Any], lists) if isinstance(lists, list) else []
    parts = [json_at(item, name) for item in items for name in ("text", "content")]
    return [json_at(job, "description"), *parts, json_at(job, "additional")]


def _smartrecruiters(job: Any) -> list[Any]:
    found = json_at(job, "jobAd", "sections")
    sections = list(cast(dict[str, Any], found).values()) if isinstance(found, dict) else []
    return [json_at(s, name) for s in sections if json_at(s, "text") for name in ("title", "text")]


def _greenhouse(job: Any) -> list[Any]:
    return [html.unescape(str(json_at(job, "content") or ""))]  # its HTML is escaped once more


# An offer's address (ats.ats_offer's, less its scheme), its API's, the keys of its title there
# and the HTML pieces of its text.
_APIS: tuple[tuple[str, str, tuple[str, ...], Callable[[Any], list[Any]]], ...] = (
    (
        r"(?:[\w-]+\.)*greenhouse\.io/(?P<slug>[^/]+)/jobs/(?P<id>\d+)",
        "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{id}",
        ("title",),
        _greenhouse,
    ),
    (
        r"jobs\.(?P<eu>eu\.)?lever\.co/(?P<slug>[^/]+)/(?P<id>[0-9a-f-]{36})",
        "https://api.{eu}lever.co/v0/postings/{slug}/{id}",
        ("text",),
        _lever,
    ),
    (
        r"jobs\.smartrecruiters\.com/(?P<slug>[^/]+)/(?P<id>\d+)(?:-[^/]*)?",
        "https://api.smartrecruiters.com/v1/companies/{slug}/postings/{id}",
        ("name",),
        _smartrecruiters,
    ),
    (
        r"(?P<slug>[^./]+)\.recruitee\.com/(?:[a-z]{2}/)?o/(?P<id>[^/]+)",
        "https://{slug}.recruitee.com/api/offers/{id}",
        ("offer", "title"),
        lambda job: [json_at(job, "offer", name) for name in ("description", "requirements")],
    ),
    (
        r"apply\.workable\.com/(?P<slug>[^/]+)/j/(?P<id>\w+)",
        "https://apply.workable.com/api/v2/accounts/{slug}/jobs/{id}",
        ("title",),
        lambda job: [json_at(job, name) for name in ("description", "requirements", "benefits")],
    ),
)


@dataclass(frozen=True)
class AtsApi:
    url: str
    title: tuple[str, ...]
    pieces: Callable[[Any], list[Any]]

    def read(self, body: str) -> tuple[str, str | None]:
        """The text and title of the API's answer; ValueError when it is no JSON."""
        job = json.loads(body)
        pieces = [html_text(p) for p in self.pieces(job) if isinstance(p, str)]
        title = json_at(job, *self.title)
        return "\n".join(filter(None, pieces)), title if isinstance(title, str) else None


def ats_api(url: str) -> AtsApi | None:
    """The API of the offer at url, when its ATS has one applAI reads; else None."""
    if not (offer := ats_offer(url)):
        return None
    address = offer[0].removeprefix("https://")
    for pattern, api, title, pieces in _APIS:
        if found := re.fullmatch(pattern, address):
            return AtsApi(api.format_map(found.groupdict(default="")), title, pieces)
    return None
