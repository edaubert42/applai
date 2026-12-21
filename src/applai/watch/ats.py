"""The addresses of offers on the ATS platforms applAI knows (watch.google and watch.details)."""

import re
from urllib.parse import unquote, urlsplit

from applai.text import fold

# Career-page host suffixes of the 25 supported ATS platforms (Taleo through Jobaffinity).
ATS_DOMAINS = frozenset({
    "taleo.net", "myworkdayjobs.com", "myworkdaysite.com", "successfactors.com", "sapsf.com",
    "successfactors.eu", "sapsf.eu", "icims.com", "oraclecloud.com", "csod.com", "greenhouse.io",
    "lever.co", "ashbyhq.com", "smartrecruiters.com", "workable.com", "teamtailor.com",
    "recruitee.com", "personio.com", "personio.de", "bamboohr.com", "jobvite.com", "breezy.hr",
    "welcomekit.co", "talent-soft.com", "digitalrecruiters.com", "digitalrecruiters.net",
    "flatchr.io", "taleez.com", "beetween.com", "beetween.fr", "softy.pro", "jobaffinity.fr",
    "jobaffinity.com",
})  # fmt: skip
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
_REQUISITION = re.compile(r"_([A-Za-z]+-?\d+)$")  # _REQ-100, _R0012345, _JR-12
_LOCALE = re.compile(r"[a-z]{2}-[A-Z]{2}")
_SITE_WORD = re.compile(r"[-_\s]*(?:careers|career|jobs|external)$", re.IGNORECASE)
_GENERIC_SITES = frozenset({"", "search", "global"})  # what is left of External, Careers


def workday_offer(url: str) -> str | None:
    """What names a Workday offer whatever its locale, site case, place or /apply suffix: its
    host and the requisition id its last job path segment ends with; None for any other URL."""
    link = urlsplit(url)
    host = (link.hostname or "").rstrip(".").lower()
    if link.scheme not in {"http", "https"} or not host.endswith(".myworkdayjobs.com"):
        return None
    segments = [s for s in link.path.split("/") if s]
    if "job" not in segments:
        return None
    after = segments[segments.index("job") + 1 :]
    while after and after[-1].lower().startswith("apply"):  # /apply, /applyManually
        after.pop()
    found = _REQUISITION.search(after[-1]) if after else None
    return f"workday {host} {found.group(1).upper()}" if found else None


def workday_company(url: str) -> str:
    """The company a Workday offer's site part names (NorthwindCareers -> Northwind): the site
    less its trailing Careers, Career, Jobs or External; empty for any other URL, and when what is
    left is empty or generic (External, Careers, Search, Global)."""
    link = urlsplit(url)
    host = (link.hostname or "").rstrip(".").lower()
    if link.scheme not in {"http", "https"} or not host.endswith(".myworkdayjobs.com"):
        return ""
    segments = [unquote(s) for s in link.path.split("/") if s]
    if "job" not in segments or segments.index("job") == 0:
        return ""
    site = segments[segments.index("job") - 1]
    if _LOCALE.fullmatch(site):
        return ""
    name = site
    while (bare := _SITE_WORD.sub("", name)) != name:
        name = bare
    name = re.sub(r"[-_\s]+", " ", name).strip()
    if name.lower() in _GENERIC_SITES:
        return ""
    return name.title() if name.islower() else name


def workday_brand(url: str, name: str) -> str:
    """The brand a Workday offer's site spells when the page's name (often a legal entity) holds
    a run of words that, compacted and folded, equals the site's name (title case when it is all
    capitals); else name."""
    site = fold(workday_company(url)).replace(" ", "")
    words = name.split()
    if site:
        for start in range(len(words)):
            for end in range(start + 1, len(words) + 1):
                run = " ".join(words[start:end])
                if fold(run).replace(" ", "") == site:
                    return run.title() if run.isupper() else run
    return name


def is_ats_host(host: str) -> bool:
    """Whether host belongs to one of the known ATS career-page domains."""
    h = host.rstrip(".").lower()
    return any(h == d or h.endswith(f".{d}") for d in ATS_DOMAINS)


def ats_offer(url: str) -> tuple[str, re.Match[str]] | None:
    """An offer's address on an ATS, its /apply or /application suffix dropped, and its match
    of _OFFERS (whose slug names the company, when the ATS has one); None for any other URL."""
    link = urlsplit(url)
    host = (link.hostname or "").rstrip(".").lower()
    if link.scheme not in {"http", "https"} or not is_ats_host(host):
        return None
    path = _SUFFIX.sub("", link.path)
    found = next((m for p in _OFFERS if (m := p.fullmatch(f"{host}{path}"))), None)
    return (f"https://{host}{path}", found) if found else None
