"""Offers posted only on an ATS, found through Google site: searches.

Google blocks applAI's own requests, so during a scan the applAI extension reads each search in
an inactive tab of the candidate's Chrome (applai.form.browser, ADR 0005). The searches come from
the profile: one per host of HOSTS and group of targets.roles, the roles filled in order while
the query stays within Google's limits, the places those of targets.search_places (none: no
search). A search is read once in REREAD_AFTER at most, first page only, MAX_PER_SCAN per scan,
those never read first, then the oldest read. Each organic result (a link holding an h3) that is
one offer on an ATS becomes a new offer, as applai.watch.wttj.add_matches does. A page that is
not a results list (Google's consent page, a captcha) is BLOCKED: recorded on the scan, which
reads no more, the search staying due.
"""

import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.models import AtsSearch
from applai.profile import Profile
from applai.text import fold
from applai.watch.details import is_consent_wall
from applai.watch.google import is_ats_host, on_google
from applai.watch.wttj import Match

HOSTS = (
    "jobs.ashbyhq.com", "jobs.lever.co", "greenhouse.io", "apply.workable.com",
    "jobs.smartrecruiters.com", "myworkdayjobs.com", "welcomekit.co", "teamtailor.com",
    "recruitee.com", "jobs.personio.com", "taleez.com", "flatchr.io", "digitalrecruiters.com",
)  # fmt: skip
MAX_WORDS, MAX_CHARS = 32, 2048  # Google's, for one query
MAX_PER_SCAN = 15
REREAD_AFTER = timedelta(hours=24)
SOURCE = "search_ats"
BLOCKED = "ats_search_blocked"  # recorded on the scan
_SEARCH = "https://www.google.com/search"
# An offer's address on its ATS, its /apply or /application suffix dropped: the company's slug
# when it names one. A company's list of offers matches none.
_OFFERS = tuple(re.compile(pattern) for pattern in (
    r"jobs\.ashbyhq\.com/(?P<slug>[^/]+)/[0-9a-f-]{36}",
    r"jobs\.(?:eu\.)?lever\.co/(?P<slug>[^/]+)/[0-9a-f-]{36}",
    r"(?:[\w-]+\.)*greenhouse\.io/(?P<slug>[^/]+)/jobs/\d+",
    r"apply\.workable\.com/(?P<slug>[^/]+)/j/\w+",
    r"jobs\.smartrecruiters\.com/(?P<slug>[^/]+)/\d+(?:-[^/]*)?",
    r"(?P<slug>[^./]+)\.wd\d+\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?[^/]+/job/.+",
    r"(?P<slug>[^./]+)\.welcomekit\.co/(?:[a-z]{2}/)?jobs/[^/]+",
    r"(?P<slug>[^./]+)\.teamtailor\.com/(?:[a-z]{2}(?:-[A-Z]{2})?/)?jobs/\d+[^/]*",
    r"(?P<slug>[^./]+)\.recruitee\.com/(?:[a-z]{2}/)?o/[^/]+",
    r"(?P<slug>[^./]+)\.jobs\.personio\.(?:com|de)/job/\d+",
    r"taleez\.com/apply/[^/]+",
    r"(?:careers\.)?flatchr\.io/(?:[a-z]{2}/)?company/(?P<slug>[^/]+)/vacancy/[^/]+",
    r"(?P<slug>[^./]+)\.flatchr\.io/(?:[a-z]{2}/)?vacancy/[^/]+",
    r"(?P<slug>[^./]+)\.digitalrecruiters\.com/(?:[a-z]{2}/)?annonce/[^/]+",
))  # fmt: skip
_SUFFIX = re.compile(r"(?:/apply|/application)?/*$")
_APPLICATION = re.compile(r"Job Application for (.+) at (.+)")
_SEPARATOR = re.compile(r" @ | - | \N{EN DASH} ")
# What a heading's part reads when it names the site, not the company (compacted, folded).
_SITES = frozenset((
    "ashby", "ashbyhq", "lever", "greenhouse", "workable", "smartrecruiters", "workday",
    "myworkdayjobs", "welcomekit", "thejungle", "welcometothejungle", "teamtailor", "recruitee",
    "personio", "taleez", "flatchr", "digitalrecruiters",
))  # fmt: skip
# What a slug adds to the company's name (teamnorthwind, northwindioinc); folded. Only a word
# that starts one is a prefix: a name may well start with io or inc (Iolite, Incline).
_SUFFIXES = ("team", "jobs", "careers", "inc", "io", "hq", "technology", "linkedin")
_PREFIXES = ("team", "jobs", "careers")
_BLOCKERS = ("unusual traffic", "trafic exceptionnel")  # Google's captcha page
_NO_MATCH = ("aucun document ne correspond", "did not match any documents")  # an empty list


def queries(profile: Profile) -> list[str]:
    """The searches to read, by host then role group; none without search_places."""
    places = profile.targets.search_places
    if not places:
        return []
    where = f"({' OR '.join(_term(place) for place in places)})"
    built: list[str] = []
    for host in HOSTS:
        group: list[str] = []
        for role in profile.targets.roles:
            if _fits(_query(host, [*group, role], where)):
                group.append(role)
                continue
            if group:
                built.append(_query(host, group, where))
            group = [role] if _fits(_query(host, [role], where)) else []  # too long alone: none
        if group:
            built.append(_query(host, group, where))
    return built


def _term(place: str) -> str:
    place = place.replace('"', "").strip()
    return place if re.fullmatch(r"\w+", place) else f'"{place}"'


def _query(host: str, roles: Sequence[str], where: str) -> str:
    what = " OR ".join(f'"{role.replace('"', "").strip()}"' for role in roles)
    return f"site:{host} ({what}) {where}"


def _fits(query: str) -> bool:
    """At most as many words as Google counts: hyphenated parts apart, OR and site: included."""
    return len(re.sub(r'[-"()]', " ", query).split()) <= MAX_WORDS and len(query) <= MAX_CHARS


def search_url(query: str) -> str:
    return f"{_SEARCH}?{urlencode({'hl': 'fr', 'q': query})}"


def next_query(
    session: Session, profile: Profile, now: datetime, scan_started: datetime, user_id: int
) -> str | None:
    """The search to read next: never read, then read longest ago, if due; none once
    MAX_PER_SCAN were read since the scan started."""
    read = {
        row.query: row.read_at
        for row in session.scalars(select(AtsSearch).where(AtsSearch.user_id == user_id))
    }
    if sum(at >= scan_started for at in read.values()) >= MAX_PER_SCAN:
        return None
    due = [q for q in queries(profile) if q not in read or read[q] <= now - REREAD_AFTER]
    due.sort(key=lambda q: (q in read, read.get(q, now)))  # stable: in the order built
    return due[0] if due else None


def record(session: Session, user_id: int, query: str, now: datetime) -> None:
    """Keep that query was read now. Does not commit; the caller serialises the posts."""
    row = session.scalar(
        select(AtsSearch).where(AtsSearch.user_id == user_id, AtsSearch.query == query)
    )
    if row is None:
        session.add(AtsSearch(user_id=user_id, query=query, read_at=now))
    else:
        row.read_at = now


class _Reader(HTMLParser):
    """The page's text, whether it holds Google's results list, and each link holding an h3."""

    def __init__(self) -> None:
        super().__init__()
        self.listed = self.captcha = False
        self.links: list[tuple[str, str]] = []  # an href, its h3's text
        self.text: list[str] = []
        self._hrefs: list[str] = []  # of each open <a>
        self._heading: tuple[str, list[str]] | None = None  # the open h3's link, and its text
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        self.listed |= attributes.get("id") in {"rso", "search"}
        self.captcha |= attributes.get("id") == "captcha-form"
        if tag in {"script", "style"}:
            self._skip += 1
        elif tag == "a":
            self._hrefs.append(attributes.get("href", ""))
        elif tag == "h3" and self._hrefs and self._heading is None:
            self._heading = (self._hrefs[-1], [])

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._hrefs:
            self._hrefs.pop()
        elif tag == "h3" and self._heading is not None:
            href, words = self._heading
            self.links.append((href, " ".join(words)))
            self._heading = None

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if self._skip or not text:
            return
        self.text.append(text)
        if self._heading is not None:
            self._heading[1].append(text)


def read_results(html: str) -> list[Match] | None:
    """The offers of a results page, in its order; none when it is not one (BLOCKED)."""
    reader = _Reader()
    reader.feed(html)
    reader.close()
    text = " ".join(reader.text)
    folded = fold(text)
    listed = reader.listed or any(fold(sentence) in folded for sentence in _NO_MATCH)
    if not listed or reader.captcha or is_consent_wall(text):
        return None
    if any(fold(blocker) in folded for blocker in _BLOCKERS):
        return None
    found = (_offer(href, heading) for href, heading in reader.links)
    return [match for match in found if match is not None]


def _offer(href: str, heading: str) -> Match | None:
    """The offer a result names, or none: off an ATS, a list of offers, or with no title."""
    link = urlsplit(href)
    if link.path == "/url" and (not link.hostname or on_google(href)):
        query = parse_qs(link.query)
        link = urlsplit((query.get("q") or query.get("url") or [""])[0])
    host = (link.hostname or "").rstrip(".").lower()
    path = _SUFFIX.sub("", link.path)
    if link.scheme not in {"http", "https"} or not is_ats_host(host):
        return None
    found = _on_ats(host, path)
    if found is None:
        return None
    title, company = _title_company(heading, found.groupdict().get("slug") or "")
    if not title:
        return None
    return Match(url=f"https://{host}{path}", title=title, company=company)


def _on_ats(host: str, path: str) -> re.Match[str] | None:
    """The offer's address on its ATS, with its slug when it names one; none: no offer's."""
    return next((m for p in _OFFERS if (m := p.fullmatch(f"{host}{path}"))), None)


def repaired_company(url: str, company: str) -> str:
    """The company of an offer the searches stored before #818 (migration 0055): its slug's name
    when the stored company does not name it (Myworkdayjobs.com, Paris) or is the slug as it is
    (Northwind54); else the stored one."""
    link = urlsplit(url)
    found = _on_ats((link.hostname or "").lower(), link.path)
    slug = (found.groupdict().get("slug") or "") if found else ""
    named = _slug_name(slug)
    if not slug or _compact(company) == _compact(named):
        return company
    as_slug = _compact(company) == _compact(slug.replace("-", " ").replace("_", " "))
    return company if _names(company, named) and not as_slug else named


def _title_company(heading: str, slug: str) -> tuple[str, str]:
    """A result's title and company. The heading's last part is often no company (the site's name,
    a place, H/F), so the company comes from the URL's slug: a heading part that names it, else the
    title's first words when they name it (dropped from the title), else the slug itself. The
    title keeps the other heading parts, less the site's name. No slug: the last part."""
    named = _slug_name(slug)
    if applied := _APPLICATION.fullmatch(heading):
        company = applied[2].strip()
        return applied[1].strip(), company if not slug or _names(company, named) else named
    parts = [part.strip() for part in _SEPARATOR.split(heading) if part.strip()]
    if not parts:
        return "", named
    parts = [parts[0], *(part for part in parts[1:] if not _is_site(part))]
    if not slug:
        return (" - ".join(parts[:-1]), parts[-1]) if len(parts) > 1 else (parts[0], "")
    # « Company - Title », as on Lever, only when the part starts the slug (brindille-studio): a
    # first part that starts with the slug is a title (« Brindille Applied AI Engineer - Paris »).
    for index, part in enumerate(parts if len(parts) > 1 else []):
        if _names(part, named, as_title=index == 0):
            return " - ".join(parts[:index] + parts[index + 1 :]), part
    words = parts[0].split()
    for count in range(len(words) - 1, 0, -1):  # « Brindille Applied AI Engineer », SmartRecruiters
        if _compact(" ".join(words[:count])) == _compact(named):
            return " - ".join([" ".join(words[count:]), *parts[1:]]), " ".join(words[:count])
    return " - ".join(parts), named


def _slug_name(slug: str) -> str:
    """A slug read as a name: words apart, its trailing digits dropped (northwind54), then its
    known prefixes and suffixes (teamnorthwind, northwind-jobs)."""
    name = slug.replace("-", " ").replace("_", " ").strip()
    name = re.sub(r"\d+$", "", name).strip() or name
    name = _unaffixed(name)
    return name.title() if name.islower() else name


def _unaffixed(name: str) -> str:
    """A name less its known prefixes and suffixes: whole words when it has several
    (northwind jobs), else the word's start or end (northwindioinc), at least 3 letters left."""
    words = name.split()
    while len(words) > 1 and words[0].lower() in _PREFIXES:
        del words[0]
    while len(words) > 1 and words[-1].lower() in _SUFFIXES:
        del words[-1]
    if len(words) != 1:
        return " ".join(words)
    word = words[0]
    while True:
        lower = word.lower()
        prefix = next((p for p in _PREFIXES if lower.startswith(p)), "")
        suffix = next((s for s in _SUFFIXES if lower.endswith(s)), "")
        if prefix and len(word) - len(prefix) >= 3:
            word = word[len(prefix) :]
        elif suffix and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)]
        else:
            return word


def _names(part: str, name: str, as_title: bool = False) -> bool:
    """Whether a heading part names the company: compacted, one starts the other. The first part,
    the title's place, only when it starts the name."""
    part, name = _compact(part), _compact(name)
    if len(part) < 3 or not name:
        return False
    return name.startswith(part) or (not as_title and part.startswith(name))


def _is_site(part: str) -> bool:
    """Whether a heading part is the ATS site's name (Myworkdayjobs.com, Teamtailor)."""
    return re.sub(r"(?:com|co|io|fr|de)$", "", _compact(part)) in _SITES


def _compact(name: str) -> str:
    return fold(name).replace(" ", "")
