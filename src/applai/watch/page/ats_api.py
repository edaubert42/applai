"""The public API of an ATS that gives an offer's text, for a page that does not.

ats_api(url) gives the API's address of an offer on one of these ATS, and how to read its answer:
its text and title, and its place and work mode when SmartRecruiters, Greenhouse or Workable
states them.
"""

import html
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from applai.text import fold
from applai.watch.aside import REMOTE
from applai.watch.ats import ats_offer
from applai.watch.page.content import Details, html_text, json_at

_Place = tuple[str | None, str | None]  # the place and the work mode (offers.work_mode's)
_WORKABLE_MODES = {"remote": REMOTE, "hybrid": "hybrid", "on_site": "onsite"}
# A Greenhouse place that says only how the job is done, folded.
_ONLY_WORK_MODES = {
    "remote",
    "full remote",
    "fully remote",
    "hybrid",
    "hybride",
    "on site",
    "onsite",
    "teletravail",
}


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


def _joined(parts: list[Any]) -> str | None:
    """A place's parts that are not empty, joined; None when there is none."""
    return ", ".join(p.strip() for p in parts if isinstance(p, str) and p.strip()) or None


def _no_place(job: Any) -> _Place:
    return None, None


def _smartrecruiters_place(job: Any) -> _Place:
    full = json_at(job, "location", "fullLocation")
    remote = json_at(job, "location", "remote") is True
    hybrid = json_at(job, "location", "hybrid") is True
    mode = None if remote == hybrid else REMOTE if remote else "hybrid"  # neither is not on site
    return _joined(full.split(",") if isinstance(full, str) else []), mode


def _greenhouse_place(job: Any) -> _Place:
    name = json_at(job, "location", "name")
    if not isinstance(name, str) or fold(name) in _ONLY_WORK_MODES:
        return None, None
    return name.strip() or None, None


def _workable_place(job: Any) -> _Place:
    found = json_at(job, "locations")
    places = [
        _joined([json_at(place, name) for name in ("city", "region", "country")])
        for place in (cast(list[Any], found) if isinstance(found, list) else [])
        if json_at(place, "hidden") is not True
    ]
    mode = json_at(job, "workplace")
    return (
        "; ".join(filter(None, places)) or None,
        _WORKABLE_MODES.get(mode) if isinstance(mode, str) else None,
    )


# An offer's address (ats.ats_offer's, less its scheme), its API's, the keys of its title there,
# the HTML pieces of its text, and its place and work mode.
_APIS: tuple[
    tuple[str, str, tuple[str, ...], Callable[[Any], list[Any]], Callable[[Any], _Place]], ...
] = (
    (
        r"(?:[\w-]+\.)*greenhouse\.io/(?P<slug>[^/]+)/jobs/(?P<id>\d+)",
        "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{id}",
        ("title",),
        _greenhouse,
        _greenhouse_place,
    ),
    (
        r"jobs\.(?P<eu>eu\.)?lever\.co/(?P<slug>[^/]+)/(?P<id>[0-9a-f-]{36})",
        "https://api.{eu}lever.co/v0/postings/{slug}/{id}",
        ("text",),
        _lever,
        _no_place,
    ),
    (
        r"jobs\.smartrecruiters\.com/(?P<slug>[^/]+)/(?P<id>\d+)(?:-[^/]*)?",
        "https://api.smartrecruiters.com/v1/companies/{slug}/postings/{id}",
        ("name",),
        _smartrecruiters,
        _smartrecruiters_place,
    ),
    (
        r"(?P<slug>[^./]+)\.recruitee\.com/(?:[a-z]{2}/)?o/(?P<id>[^/]+)",
        "https://{slug}.recruitee.com/api/offers/{id}",
        ("offer", "title"),
        lambda job: [json_at(job, "offer", name) for name in ("description", "requirements")],
        _no_place,
    ),
    (
        r"apply\.workable\.com/(?P<slug>[^/]+)/j/(?P<id>\w+)",
        "https://apply.workable.com/api/v2/accounts/{slug}/jobs/{id}",
        ("title",),
        lambda job: [json_at(job, name) for name in ("description", "requirements", "benefits")],
        _workable_place,
    ),
)


@dataclass(frozen=True)
class AtsApi:
    url: str
    title: tuple[str, ...]
    pieces: Callable[[Any], list[Any]]
    place: Callable[[Any], _Place]

    def read(self, body: str) -> Details:
        """What the API's answer says of the offer; ValueError when it is no JSON."""
        job = json.loads(body)
        pieces = [html_text(p) for p in self.pieces(job) if isinstance(p, str)]
        title = json_at(job, *self.title)
        location, work_mode = self.place(job)
        return Details(
            "\n".join(filter(None, pieces)),
            title=title if isinstance(title, str) else None,
            location=location,
            work_mode=work_mode,
        )


def ats_api(url: str) -> AtsApi | None:
    """The API of the offer at url, when its ATS has one applAI reads; else None."""
    if not (offer := ats_offer(url)):
        return None
    address = offer[0].removeprefix("https://")
    for pattern, api, title, pieces, place in _APIS:
        if found := re.fullmatch(pattern, address):
            return AtsApi(api.format_map(found.groupdict(default="")), title, pieces, place)
    return None
