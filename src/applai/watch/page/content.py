"""What an offer's page says, read from its HTML alone: no HTTP, no session, no offer.

read_page(html) reads the page's JobPosting JSON-LD when it has one, else its main text. The
description always comes from the page: its main text when that holds the JSON-LD's description
and more (a posting often stops before the profile and the key facts), else the JSON-LD's. The
rest comes from the JSON-LD: the work mode (remote only: schema.org has no hybrid), the years
required (monthsOfExperience ÷ 12, rounded down) and the salary (baseSalary, else
estimatedSalary). The company is the JSON-LD's, else the name in the page's hiringOrganization
microdata (SmartRecruiters), when it has only one. LinkedIn's public page marks the offer's text
(linkedin_text), which is then the whole description. page_images(html) gives the page's icon links,
then its og:images.
"""

import json
import math
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from typing import Any, cast

from applai.text import fold
from applai.watch.aside import REMOTE

# How Google's consent page opens, in lowercase, in the languages of the candidate's alerts.
_CONSENT_WALLS = (
    "before you continue to google",
    "avant d'accéder à google",
    "avant de continuer sur google",
)
_LINKEDIN_TEXT = "show-more-less-html__markup"  # the class of the offer's text on LinkedIn's page
_RIGHT_QUOTE = "\N{RIGHT SINGLE QUOTATION MARK}"
# What a page says when it no longer takes applications, folded (applai.text.fold).
_CLOSED_MARKERS = tuple(
    fold(marker)
    for marker in (
        "n'accepte plus de candidatures",
        "no longer accepting applications",
        "offre expirée",
        "cette offre a expiré",
        "offre pourvue",
        "cette offre d'emploi n'est plus disponible",  # Workable's
        "les candidatures ne sont pas acceptées pour le moment",  # LinkedIn's
        "les candidatures ne sont plus acceptées",  # LinkedIn's too
        "la page recherchée ne peut être trouvée",  # eFinancialCareers', read in Chrome: its 404
    )
)
_SKIPPED = {"head", "script", "style", "noscript", "template", "svg", "nav", "header", "footer"}
# The elements whose text is never a part of a name.
_UNNAMED = {"script", "style", "svg", "template", "noscript"}
# The elements with no end tag.
_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}
_BLOCKS = {
    "br",
    "p",
    "div",
    "li",
    "tr",
    "section",
    "article",
    "main",
    "blockquote",
    "pre",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
}


@dataclass(frozen=True)
class Details:
    """What a page says about its offer; logos and page_logos are candidate URLs, best first, as
    written: the posting's own logo, and the page's og:image and icons, which are the site's."""

    description: str
    title: str | None = None  # the posting's, else og:title, else the page's <title>
    company: str | None = None
    location: str | None = None
    address: str | None = None  # the street, postal code and city of a place that gives a street
    contract: str | None = None
    salary: str | None = None
    work_mode: str | None = None  # from a page, only remote: schema.org has no hybrid
    years_required: int | None = None
    logos: tuple[str, ...] = ()
    page_logos: tuple[str, ...] = ()
    closed: bool = False  # the posting ended (validThrough) or the page says it is closed
    sign_in: bool = False  # no posting, and a password field outside header, nav and footer
    posting: bool = False  # the page has a JobPosting


def html_text(html: str) -> str:
    """The text of a piece of HTML, one line per block."""
    return _Page.of(html).text()


def read_page(html: str) -> Details:
    """What an offer's page says: from its JobPosting JSON-LD, else from its main text."""
    page = _Page.of(html)
    posting = next((item for block in page.json_ld for item in _postings(_json(block))), None)
    title = page.og_title or " ".join(page.title.split()) or None
    # Several hiring organizations are a list of offers, or another offer's: none is taken.
    hiring = " ".join(page.hiring.split()) or None if page.organizations == 1 else None
    if posting is None:
        text = page.text()
        return Details(
            page.linkedin_text() or text,
            title=title,
            company=hiring,
            page_logos=(*page.og_images, *page.icons),
            closed=_closed(text, None),
            sign_in=page.password,
        )
    organization = posting.get("hiringOrganization")
    logo = json_at(organization, "logo")
    location_type = posting.get("jobLocationType")
    return Details(
        page.linkedin_text()
        or _description(page.text(), html_text(str(posting.get("description") or ""))),
        posting=True,
        title=_string(posting.get("title")) or title,
        company=_string(json_at(organization, "name")) or _string(organization) or hiring,
        location="; ".join(filter(None, map(_place, _list(posting.get("jobLocation"))))) or None,
        address=next(filter(None, map(_address, _list(posting.get("jobLocation")))), None),
        contract=", ".join(_strings(posting.get("employmentType"))) or None,
        salary=_salary(posting.get("baseSalary")) or _salary(posting.get("estimatedSalary")),
        work_mode=REMOTE if "TELECOMMUTE" in map(str.upper, _strings(location_type)) else None,
        years_required=_years(posting.get("experienceRequirements")),
        logos=tuple(_strings(json_at(logo, "url") or logo)),
        page_logos=(*page.og_images, *page.icons),
        closed=_closed(page.text(), posting.get("validThrough")),
    )


def linkedin_text(html: str) -> str:
    """The offer's text on its public LinkedIn page; empty on another page, a sign-in one say."""
    return _Page.of(html).linkedin_text()


def page_images(html: str) -> tuple[list[str], list[str]]:
    """A page's icon links, then its og:images, as written."""
    page = _Page.of(html)
    return page.icons, page.og_images


def is_consent_wall(text: str) -> bool:
    """Whether text is Google's consent page, which a request without cookies gets."""
    text = text.replace(_RIGHT_QUOTE, "'").lower()
    return any(opening in text for opening in _CONSENT_WALLS)


def json_at(value: Any, *keys: str) -> Any:
    """The value at keys in nested JSON objects; None where one is missing."""
    for key in keys:
        value = cast(dict[str, Any], value).get(key) if isinstance(value, dict) else None
    return value


def _closed(text: str, valid_through: Any) -> bool:
    """Whether a posting's validThrough is before today (UTC), or its page text says it closed."""
    ended = _string(valid_through)
    try:
        if ended and date.fromisoformat(ended[:10]) < datetime.now(UTC).date():
            return True
    except ValueError:
        pass  # not a date: the text still tells
    folded = f" {fold(text)} "
    return any(f" {marker} " in folded for marker in _CLOSED_MARKERS)


def _description(page: str, posting: str) -> str:
    """The page's text when it holds the posting's description and more, else the posting's.

    A posting's description often stops before the profile and the key facts the page shows;
    a page drawn by script has no such text, and the posting is all there is. Spaces are left
    out: a posting may glue the words of two blocks together.
    """
    squeezed = "".join(page.split())
    return page if posting and "".join(posting.split()) in squeezed else posting


class _Page(HTMLParser):
    """A page's JSON-LD blocks, its og:image and icon links, its title, og:title's first, its
    hiringOrganization microdata's name, and its text, main's apart."""

    def __init__(self) -> None:
        super().__init__()
        self.json_ld: list[str] = []
        self.og_images: list[str] = []
        self.icons: list[str] = []
        self.og_title = ""
        self.title = ""  # the <title> tag's text
        self.password = False  # a password field outside the skipped tags: a sign-in page
        self.hiring = ""  # the name in the hiringOrganization microdata
        self.organizations = 0  # the hiringOrganization elements
        # Each open element's tag, and whether its content is the "organization"'s or its "name".
        self._open: list[tuple[str, str]] = []
        self._all: list[str] = []
        self._main: list[str] = []
        self._linkedin: list[str] = []  # LinkedIn's text of the offer
        self._linkedin_at: float | None = None  # how deep its element is; inf once it ended
        self._skipped = self._in_main = 0
        self._in_json = self._in_title = False

    @classmethod
    def of(cls, html: str) -> "_Page":
        page = cls()
        page.feed(html)
        page.close()
        return page

    def text(self) -> str:
        """The main element's text if it has any, else the page's; one line per block."""
        return _lines(self._main if "".join(self._main).strip() else self._all)

    def linkedin_text(self) -> str:
        """The text LinkedIn's public page marks as the offer's, one line per block."""
        return _lines(self._linkedin)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "script" and values.get("type", "").lower() == "application/ld+json":
            self._in_json = True
            self.json_ld.append("")
        elif tag == "meta" and "og:image" in (values.get("property"), values.get("name")):
            self.og_images += filter(None, [values.get("content")])
        elif tag == "meta" and "og:title" in (values.get("property"), values.get("name")):
            self.og_title = self.og_title or " ".join(values.get("content", "").split())
        elif tag == "link" and "icon" in values.get("rel", "").lower().split():
            self.icons += filter(None, [values.get("href")])
        elif tag == "input" and values.get("type", "").lower() == "password":
            self.password = self.password or not self._skipped
        # The first one only: an <svg> of the page has its own titles.
        self._in_title = self._in_title or (tag == "title" and not self.title.strip())
        self._skipped += tag in _SKIPPED
        self._in_main += tag == "main"
        self._break(tag)
        if self._linkedin_at is None and _LINKEDIN_TEXT in values.get("class", "").split():
            self._linkedin_at = len(self._open)
        self._microdata(tag, values)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self._open) - 1, -1, -1):
            if self._open[index][0] == tag:  # it also ends the elements left open in it
                del self._open[index:]
                break
        if self._linkedin_at is not None and len(self._open) <= self._linkedin_at:
            self._linkedin_at = math.inf  # the first one only
        self._in_json = self._in_json and tag != "script"
        self._in_title = self._in_title and tag != "title"
        self._skipped = max(0, self._skipped - (tag in _SKIPPED))
        self._in_main = max(0, self._in_main - (tag == "main"))
        self._break(tag)

    def handle_data(self, data: str) -> None:
        if self._in_json:
            self.json_ld[-1] += data
        elif self._in_title:
            self.title += data
        else:
            if self._open and self._open[-1][1] == "name":
                self.hiring += data
            if not self._skipped:
                self._all.append(data)
                if self._in_main:
                    self._main.append(data)
                if self._linkedin_at is not None and len(self._open) > self._linkedin_at:
                    self._linkedin.append(data)

    def _microdata(self, tag: str, values: dict[str, str]) -> None:
        """Follow the hiringOrganization microdata. An itemprop="name" is a property of the
        nearest item around it: one in an item nested there is not the organization's."""
        within = self._open[-1][1] if self._open else ""
        props = values.get("itemprop", "").split()
        named = within == "organization" and "name" in props and not self.hiring.strip()
        if named:
            self.hiring = values.get("content", "")
        if "hiringOrganization" in props:
            within = "organization"
            self.organizations += 1
        elif "itemscope" in values or tag in _UNNAMED:
            within = ""
        elif named and "content" not in values:
            within = "name"
        if tag not in _VOID:
            self._open.append((tag, within))

    def _break(self, tag: str) -> None:
        if tag in _BLOCKS:
            self._all.append("\n")
            self._main.append("\n")
            self._linkedin.append("\n")


def _lines(chunks: list[str]) -> str:
    lines = "".join(chunks).split("\n")
    return "\n".join(" ".join(line.split()) for line in lines if line.strip())


def _json(block: str) -> Any:
    try:
        return json.loads(block)
    except json.JSONDecodeError:
        return None


def _postings(data: Any) -> Iterator[dict[str, Any]]:
    for item in _list(data):
        if isinstance(item, list):
            yield from _postings(item)
        elif isinstance(item, dict):
            if "JobPosting" in _strings(json_at(item, "@type")):
                yield cast(dict[str, Any], item)
            yield from _postings(json_at(item, "@graph") or [])


def _place(place: Any) -> str | None:
    address = json_at(place, "address")
    if isinstance(address, dict):
        parts = [json_at(address, "addressLocality"), json_at(address, "postalCode")]
        return " ".join(_strings(parts)) or None
    return _string(address or place)


def _address(place: Any) -> str | None:
    """A place's street, postal code and city, when its address gives a street; else None."""
    address = json_at(place, "address")
    if not (street := _string(json_at(address, "streetAddress"))):
        return None
    city = " ".join(_strings([json_at(address, "postalCode"), json_at(address, "addressLocality")]))
    return ", ".join(filter(None, [street, city]))


def _salary(salary: Any) -> str | None:
    """A baseSalary as text: its amount or range, its currency, its unit."""
    value = json_at(salary, "value")
    bounds = _strings([json_at(value, "minValue"), json_at(value, "maxValue")])
    amount = "-".join(bounds) or _string(json_at(value, "value")) or _string(value)
    if not amount:
        return _string(salary)
    text = " ".join(_strings([amount, json_at(salary, "currency")]))
    unit = _string(json_at(value, "unitText"))
    return f"{text} per {unit.lower()}" if unit else text


def _years(requirements: Any) -> int | None:
    """The years an experienceRequirements asks: its monthsOfExperience ÷ 12, rounded down."""
    for requirement in _list(requirements):
        try:
            months = float(_string(json_at(requirement, "monthsOfExperience")) or "nan")
        except ValueError:
            continue
        if math.isfinite(months) and months >= 0:
            return int(months // 12)
    return None


def _list(value: Any) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else [value]


def _strings(value: Any) -> list[str]:
    return [text for item in _list(value) if (text := _string(item))]


def _string(value: Any) -> str | None:
    """A JSON-LD value as text, when it is a string or a number."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    return str(value).strip() or None
