"""A company's Glassdoor rating, shown on the cards of the offers it hires for.

Glassdoor blocks plain fetches, so during a scan the applAI extension reads the search for a
company in an inactive tab of the candidate's Chrome (applai.api.browser). A rating belongs to a
company, not to an offer: kept once per company, two names being the same company when
applai.watch.match.offer.company_names says so, and read again after REREAD_AFTER. A page that is
not the results (a captcha, an error page) stores nothing and the company is asked again after
RETRY_AFTER; the page's own markup is read by data-test only. The card that gives the rating also
gives its square logo, kept for a company with none yet (applai.api.browser).
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import unquote, urlencode, urljoin, urlsplit

from pydantic import BaseModel
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from applai.models import CompanyRating, Offer, OfferOrigin, OfferState
from applai.watch.alerts import VOID_TAGS
from applai.watch.match.offer import company_names

SITE = "https://www.glassdoor.fr"
MEDIA = "media.glassdoor.com"  # the host of the cards' logos, which answers only Chrome
MAX_PER_SCAN = 20
REREAD_AFTER = timedelta(days=30)
RETRY_AFTER = timedelta(days=1)
UNREADABLE = "glassdoor_unreadable"  # recorded on the scan
_PROFILE = re.compile(r"/Présentation/Travailler-chez-.+-EI_IE\d+\.\d+,\d+\.htm")
_RATING = re.compile(r"(\d)[,.](\d)\s*★")
_WAITING = (OfferState.NEW, OfferState.DESCRIBED, OfferState.TRIAGED)


class Rating(BaseModel):
    """A company's Glassdoor rating and its page."""

    rating: float
    url: str


@dataclass
class Employer:
    name: str = ""
    url: str = ""
    rating: float | None = None
    logo: str = ""  # its card's first image on MEDIA, the square logo


def _media(src: str) -> str:
    """src, an image's, when it is on Glassdoor's MEDIA: the only images the extension fetches."""
    try:
        url = urljoin(SITE, src)
        return url if urlsplit(url).netloc == MEDIA and url.startswith("https://") else ""
    except ValueError:  # a broken host
        return ""


@dataclass
class Search:
    readable: bool = False  # it holds the results header or a card
    employers: list[Employer] = field(default_factory=list[Employer])


class _Reader(HTMLParser):
    """An employer is a company card in a link to its page, its name the card's first span."""

    def __init__(self) -> None:
        super().__init__()
        self.search = Search()
        self._links: list[str] = []  # the href of each open <a>
        self._depth = 0  # elements open in the current card, the card included
        self._span: int | None = None  # the depth of the name's span, while it is open
        self._named = False
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        if tag == "a":
            self._links.append(attributes.get("href", ""))
        marker = attributes.get("data-test")
        self.search.readable |= marker in {"companies-module", "company-card"}
        if tag == "img" and self._depth:
            employer = self.search.employers[-1]
            employer.logo = employer.logo or _media(attributes.get("src", ""))
        if tag in VOID_TAGS or not (self._depth or marker == "company-card"):
            return
        if not self._depth:
            profiles = (href for href in reversed(self._links) if _PROFILE.search(unquote(href)))
            link = next(profiles, "")
            self.search.employers.append(Employer(url=SITE + urlsplit(link).path if link else ""))
            self._named, self._text = False, []
        employer = self.search.employers[-1]
        href = attributes.get("href", "")
        if tag == "a" and not employer.url and _PROFILE.search(unquote(href)):  # inside the card
            employer.url = SITE + urlsplit(href).path
        self._depth += 1
        if tag == "span" and not self._named and self._span is None:
            self._span = self._depth

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._links:
            self._links.pop()
        if not self._depth or tag in VOID_TAGS:
            return
        if self._span == self._depth:
            self._span, self._named = None, True
        self._depth -= 1
        if not self._depth:
            employer = self.search.employers[-1]
            rating = _RATING.search(" ".join(self._text))
            employer.rating = float(f"{rating[1]}.{rating[2]}") if rating else None

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if not (self._depth and text):
            return
        self._text.append(text)
        if self._span is not None:
            employer = self.search.employers[-1]
            employer.name = f"{employer.name} {text}".strip()


def read_search(html: str) -> Search:
    """The employers of a search page that have a link to their Glassdoor page, in its order."""
    reader = _Reader()
    reader.feed(html)
    reader.close()
    search = reader.search
    search.employers = [e for e in search.employers if e.url and e.name]
    return search


def search_url(company: str) -> str:
    return f"{SITE}/Search/results.htm?{urlencode({'keyword': company})}"


def next_company(
    session: Session,
    skip: Callable[[Session, Offer], bool],
    now: datetime,
    scan_started: datetime,
    user_id: int,
) -> str | None:
    """The company to read next: the newest offer's whose rating is not known or is due again.

    Offers waiting for the candidate (new, described, triaged) that screening does not set
    aside, never the old workflow's; and offers added by hand, accepted at once, that have no
    logo. At most MAX_PER_SCAN companies are asked in a scan.
    skip, handed in by the caller (ADR 0018), says whether a new or a by-hand offer asks for
    nothing (applai.pipeline.scan_reads); the caller commits.
    """
    read = session.scalar(
        select(func.count()).where(
            CompanyRating.user_id == user_id, CompanyRating.read_at >= scan_started
        )
    )
    if (read or 0) >= MAX_PER_SCAN:
        return None
    rows = list(session.scalars(select(CompanyRating).where(CompanyRating.user_id == user_id)))
    offers = session.scalars(
        select(Offer)
        .where(Offer.user_id == user_id, or_(
            and_(Offer.state.in_(_WAITING), Offer.origin != OfferOrigin.OLD_WORKFLOW),
            and_(Offer.state == OfferState.ACCEPTED, Offer.origin == OfferOrigin.MANUAL)))
        .order_by(Offer.id.desc())
    ).all()  # fmt: skip
    for offer in offers:
        names = company_names(offer.company)
        if not names or any(names & set(row.names) and row.due_at > now for row in rows):
            continue
        if offer.state in (OfferState.NEW, OfferState.ACCEPTED) and skip(session, offer):
            continue
        return offer.company
    return None


def record(
    session: Session, user_id: int, company: str, search: Search | None, now: datetime
) -> str | None:
    """Keep what the search for company gave, or (search none) that its page was unreadable.

    The first employer whose name is the company's gives the rating, else the longest whose name
    is the company's first words; none gives no rating. An
    unreadable page leaves a rating already kept. Answers that employer's logo, if its card
    shows one. Does not commit.
    """
    names = company_names(company)
    rows = session.scalars(select(CompanyRating).where(CompanyRating.user_id == user_id)).all()
    row = next((r for r in rows if names & set(r.names)), None)
    if row is None:
        row = CompanyRating(user_id=user_id, company=company, names=sorted(names),
                            rating=None, url=None, read_at=now, due_at=now)  # fmt: skip
        session.add(row)
    row.names = sorted(names | set(row.names))
    row.read_at = now
    if search is None:
        row.due_at = now + RETRY_AFTER
        return None
    found = next((e for e in search.employers if company_names(e.name) & names), None)
    # Glassdoor names a company short: « Acme » for « Acme Robotics Systems ».
    short = [e for e in search.employers if any(_leads(n, names) for n in company_names(e.name))]
    found = found or max(short, key=lambda e: len(e.name), default=None)
    row.rating = found.rating if found else None
    row.url = found.url if found and found.rating is not None else None
    row.due_at = now + REREAD_AFTER
    return (found.logo if found else "") or None


def _leads(name: str, names: set[str]) -> bool:
    """Whether name's words are the first words of one of names."""
    return any(other.startswith(f"{name} ") for other in names)


def ratings(session: Session, user_id: int, companies: list[str]) -> dict[str, Rating]:
    """The rating kept for each of companies that has one."""
    rows = session.scalars(
        select(CompanyRating).where(
            CompanyRating.user_id == user_id, CompanyRating.rating.is_not(None)
        )
    ).all()
    by_name: dict[str, int] = {}
    for index, row in enumerate(rows):
        for name in row.names:
            by_name.setdefault(name, index)
    found: dict[str, Rating] = {}
    for company in dict.fromkeys(companies):
        matches = [by_name[name] for name in company_names(company) if name in by_name]
        row = rows[min(matches)] if matches else None  # the first row, whichever name it matches
        if row is not None and row.rating is not None and row.url:
            found[company] = Rating(rating=row.rating, url=row.url)
    return found
