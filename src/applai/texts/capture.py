"""Form capture, its first step: where an accepted offer's application form lives.

find_form() runs, with no model, right after the candidate accepts an offer. The form's URL
is the offer's URL when it is on a known ATS host. An offer from a board (searched) waits first
for the extension to read its Google Jobs search, once (applai.api.browser): the employer's or ATS
link of its card is the form; with none, it is found as follows. Else the first link of the
offer's page to one; else the page's own apply link, for boards that host the form themselves.
A LesJeudis offer's form is the external_apply_url of LesJeudis's API
(details.lesjeudis_api_url): its page is drawn by script. A Workday form opens at its job's
/apply/applyManually URL, so « Postuler » is never clicked. Only pages read over HTTP are read
(applai.watch.details): an offer from Google gets an error asking the candidate to paste the URL, as
does a page with no link. A LinkedIn, JobTeaser or Welcome to the Jungle (job page) offer waits
instead for the extension to fetch its page with the browser's session, once (applai.api.browser):
linkedin_apply_url(), jobteaser_apply_url() and wttj_apply_url() take the form's URL from its
Postuler link; a Welcome to the Jungle job with no apply_url has its form on the site. When
a page's own rule finds none, _in_page() looks in the page: a Postuler link wrapping the URL, an
apply or extern key of its data (a JobTeaser button with no link: its externUrl), a link to an ATS.
A Postuler link to the page itself is no form. A page with none (page_no_form, jobteaser_no_link)
is read by the form_reader agent, which clicks its « Postuler » (applai.texts.form_reader).
The URL stored, found, taken from a Postuler link or pasted, is the one its redirects land on
(landed()): the extension judges the site the form is on. The application stays created: it
moves when its form's fields are read.

Its fields are read by the form_reader agent in Chrome (applai.texts.form_reader, ADR 0013), whose
output schema is built from FIELDS_SCHEMA.
"""

import json
import re
from html import unescape
from html.parser import HTMLParser
from typing import Any, Literal, get_args
from urllib.parse import parse_qs, urldefrag, urljoin, urlsplit, urlunsplit

import httpx2
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.database import hold_write_lock
from applai.models import Application, Offer
from applai.offers.duplicates import go_on
from applai.text import fold
from applai.watch.details import (
    PageError,
    lesjeudis_api_url,
    lesjeudis_offer,
    on_jobteaser,
    on_linkedin,
    read_by_extension,
)
from applai.watch.google import direct_form, direct_links

# One list, no ATS-specific code yet: which ATS deserve a script comes from the first offers.
ATS_HOSTS = ("ashbyhq.com", "lever.co", "greenhouse.io", "workable.com", "teamtailor.com",
             "welcometothejungle.com", "smartrecruiters.com", "myworkdayjobs.com",
             "myworkdaysite.com", "recruitee.com")  # fmt: skip
# The alert boards (applai.watch.alerts) whose apply link opens a form on the board itself.
BOARD_HOSTS = ("hellowork.com",)
GOOGLE = "alert_google"  # the source of offers from Google's alerts (applai.watch.alerts)
# A LinkedIn or JobTeaser offer's form_url_error: its page is to be fetched by the extension, or
# has no link.
LINKEDIN_WAITING, LINKEDIN_NO_LINK = "linkedin_waiting", "linkedin_no_link"
JOBTEASER_WAITING, JOBTEASER_NO_LINK = "jobteaser_waiting", "jobteaser_no_link"
# A board's offer whose Google Jobs search the extension is to read first (applai.api.browser).
GOOGLE_WAITING = "google_waiting"
# A Welcome to the Jungle job page the extension is to fetch: its Postuler may leave the site.
WTTJ_WAITING = "wttj_waiting"
WAITING = (LINKEDIN_WAITING, JOBTEASER_WAITING, GOOGLE_WAITING, WTTJ_WAITING)
_APPLY = re.compile(r"\b(postuler|candidater|apply)\b", re.IGNORECASE)
WORKDAY_HOSTS = ("myworkdayjobs.com", "myworkdaysite.com")
_APPLY_TAIL = re.compile(r"/apply(/.*)?$")  # Workday's apply pages under a job's URL
WTTJ_HOSTS = ("welcometothejungle.com", "www.welcometothejungle.com")
_WTTJ_JOB = re.compile(r"/[a-z]{2}/companies/[^/]+/jobs/[^/]+/?")  # a job's page, not its /apply


MAX_LABEL, MAX_OPTIONS, MAX_FIELDS = 1000, 500, 500  # as extension/forms.js keeps them
MAX_TEXT = 20_000  # characters of a field's value
type FieldType = Literal[
    "text", "email", "phone", "number", "file", "select", "radio", "checkbox", "textarea"
]  # the form_reader agent's; a form read by the extension before it also had "month" pairs


class FormField(BaseModel):
    """One control of a form, as the extension's reader lists it (extension/forms.js)."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=MAX_LABEL)
    # month: filled MM/YYYY; password: a sign-in page, never stored (browser.py)
    type: FieldType | Literal["month", "password"]
    required: bool
    options: list[str] = Field(max_length=MAX_OPTIONS)
    # The name of its add-another section, none outside one: the extension's alone, not the
    # form_capture agent's (FIELDS_SCHEMA). The form_filler adds blocks by it.
    section: str | None = Field(None, min_length=1, max_length=MAX_LABEL)
    # A file field whose input takes several files (multiple); none: one, as a form read before.
    multiple: bool | None = None
    # The most characters a text box takes (maxlength); none: no limit, or a form read before.
    max_chars: int | None = Field(None, ge=1)


# What a captcha's response control is named; the extension never reads them (extension/forms.js)
# and its label, when the page gives none, is its name.
CAPTCHA_RESPONSES = ("g-recaptcha-response", "h-captcha-response", "cf-turnstile-response")


def without_captcha(fields: list[FormField]) -> list[FormField]:
    """The fields but a captcha's response: it is the captcha's, never a question to answer."""
    return [field for field in fields if field.label.strip().lower() not in CAPTCHA_RESPONSES]


FIELDS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "fields": {
            "type": "array",
            "maxItems": MAX_FIELDS,
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string", "minLength": 1, "maxLength": MAX_LABEL},
                    "type": {"enum": list(get_args(FieldType.__value__))},
                    "required": {"type": "boolean"},
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": MAX_OPTIONS,
                    },
                    "multiple": {"type": "boolean"},  # optional: a file field's
                    "max_chars": {"type": "integer", "minimum": 1},  # optional: a text box's
                },
                "required": ["label", "type", "required", "options"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["fields"],
    "additionalProperties": False,
}


class FormNotFound(Exception):
    """An offer whose form's URL was not found; its message is a code the page words."""


def find_form(engine: Engine, application_id: int, http: httpx2.Client) -> None:
    """Record on the application its form's URL, or why it was not found; commits.

    A URL the candidate pasted while the page was read is kept, and nothing is written on an
    application taken over by hand meanwhile (applai.apply.by_hand). A form that is another
    application's drops one of the two (applai.offers.duplicates).
    """
    with Session(engine, expire_on_commit=False) as session:
        application = session.get_one(Application, application_id)
        offer = session.get_one(Offer, application.offer_id)
        session.commit()  # no transaction is held while the page is read
        found, error = look_up(offer, http)
        hold_write_lock(session)  # a paste or a take-over lands before or after, whole
        session.refresh(application)
        if application.form_url is None and application.by_hand_at is None:
            application.form_url, application.form_url_error = found, error
            go_on(session, application, found)
        session.commit()


def look_up(
    offer: Offer, http: httpx2.Client, search: bool = True
) -> tuple[str | None, str | None]:
    """The offer's form URL after its redirects, or None and why; without search, a board's offer
    is not searched on Google Jobs. Nothing escapes: the row says what to do."""
    try:
        return landed(form_url(offer, http, search), http), None
    except FormNotFound as not_found:
        return None, str(not_found)
    except Exception as unexpected:  # only the type: a message may hold a URL, and a token
        return None, f"page_not_read:{type(unexpected).__name__}"


def found_by_search(
    offer: Offer, html: str | None, http: httpx2.Client
) -> tuple[str | None, str | None]:
    """The form a board's offer's Google Jobs page gives, after its redirects: its card's
    employer or ATS link (applai.watch.google.direct_form). With none, or no page, the form is found
    as without the search (look_up)."""
    link = direct_form(html, offer.title, offer.company, offer.location) if html else None
    if link:
        return landed(_manually(link), http), None
    return look_up(offer, http, search=False)


def searched(offer: Offer) -> bool:
    """Whether a Google Jobs search may find the offer's form off its board: an offer neither on
    an ATS nor on its employer's site, nor LinkedIn's (Easy Apply, or a link to the employer),
    nor from a Google alert (its link was ranked already). Without a company, any card would
    match its title."""
    return not (
        on_ats(offer.url)
        or on_linkedin(offer.url)
        or offer.source == GOOGLE
        or not fold(offer.company)
        or direct_links([offer.url], offer.company)
    )


def form_url(offer: Offer, http: httpx2.Client, search: bool = True) -> str:
    """The URL of the offer's form; raises FormNotFound. A board's offer waits first for its
    Google Jobs search (searched), unless search is False. A Welcome to the Jungle job page waits
    for the extension to fetch it (wttj_apply_url)."""
    if on_wttj_job(offer.url):
        raise FormNotFound(WTTJ_WAITING)  # the extension fetches its page (applai.api.browser)
    if on_ats(offer.url):
        return _manually(offer.url)
    if search and searched(offer):
        raise FormNotFound(GOOGLE_WAITING)  # the extension reads Google's page (applai.api.browser)
    if on_linkedin(offer.url):
        raise FormNotFound(LINKEDIN_WAITING)  # the extension fetches its page (applai.api.browser)
    if on_jobteaser(offer.url):
        raise FormNotFound(JOBTEASER_WAITING)  # likewise
    # HelloWork's offer page is the extension's (Cloudflare), its form page is read here.
    if (read_by_extension(offer.url) and not _on_board(offer.url)) or offer.source == GOOGLE:
        raise FormNotFound("page_not_ours")
    api = lesjeudis_api_url(offer.url)  # its form is in the API: the page is drawn by script
    try:
        response = http.get(api or offer.url)
        response.raise_for_status()
    except httpx2.HTTPStatusError as error:
        raise FormNotFound(f"page_http:{error.response.status_code}") from None
    except httpx2.HTTPError as error:  # a message may hold the URL, which may hold a token
        raise FormNotFound(f"page_not_read:{type(error).__name__}") from None
    if api:
        return _lesjeudis_form(response.text)
    page = str(response.url)  # after redirects, which may end on the ATS
    links = [(urljoin(page, href), text) for href, text in _Links.of(response.text)]
    links = [(url, text) for url, text in links if urlsplit(url).scheme in ("http", "https")]
    # A Postuler link to the page itself (HelloWork's #postuler) only shows a block: no form.
    here = urldefrag(page).url
    applies = [u for u, text in links if _APPLY.search(text) and urldefrag(u).url != here]
    found = (
        ([page] if on_ats(page) else [])
        + [url for url, _ in links if on_ats(url) and urlsplit(url).path.strip("/")]
        + [_wrapped(page, url) or url for url in applies]
    )
    if found:
        return _manually(found[0])
    if url := _in_page(page, response.text):
        return _manually(url)
    raise FormNotFound("page_no_form")


def _lesjeudis_form(body: str) -> str:
    """The external_apply_url of a LesJeudis API's answer when it is an http(s) URL."""
    try:
        url = lesjeudis_offer(body).get("external_apply_url")
    except PageError:
        raise FormNotFound("page_not_read:PageError") from None
    if not (isinstance(url, str) and urlsplit(url).scheme in ("http", "https")):
        raise FormNotFound("page_no_form")
    return _manually(url)


def linkedin_apply_url(page: str, html: str) -> str:
    """The form's URL in a LinkedIn job page's HTML (fetched at page); raises FormNotFound.

    It is the url parameter of the page's linkedin.com/safety/go/ link labeled Postuler / Apply,
    without its utm_* parameters. LinkedIn's own Easy Apply is no such link.
    """
    for href, text in _Links.of(html):
        link = urlsplit(urljoin(page, href))
        if not (on_linkedin(link.geturl()) and link.path.rstrip("/") == "/safety/go"):
            continue
        if not _APPLY.search(text):
            continue
        target = parse_qs(link.query).get("url", [""])[0]
        parts = urlsplit(target)
        if parts.scheme in ("http", "https") and parts.hostname:
            kept = [q for q in parts.query.split("&") if not q.lower().startswith("utm_")]
            return _manually(urlunsplit(parts._replace(query="&".join(q for q in kept if q))))
    if url := _in_page(page, html):
        return _manually(url)
    raise FormNotFound(LINKEDIN_NO_LINK)


def jobteaser_apply_url(page: str, html: str) -> str:
    """The form's URL in a JobTeaser offer's HTML (fetched at page); raises FormNotFound.

    It is the href of the first link labeled Postuler / Apply that leaves JobTeaser: an ATS, or
    the employer's careers site, where applAI clicks nothing more. A Postuler button with no href
    has none: the URL is then looked for in the page (_in_page), as its externUrl.
    """
    for href, text in _Links.of(html):
        link = urljoin(page, href)
        leaves = urlsplit(link).scheme in ("http", "https") and not on_jobteaser(link)
        if leaves and _APPLY.search(text):
            return _manually(link)
    if url := _in_page(page, html):
        return _manually(url)
    raise FormNotFound(JOBTEASER_NO_LINK)


_WTTJ_APPLY_URL = re.compile(r'\\?"apply_url\\?"\s*:\s*\\?"(.*?)\\?"')  # null: no such match
_WTTJ_BUTTON = "job_header-button-apply"


class _ApplyButtons(HTMLParser):
    """The hrefs of a Welcome to the Jungle job page's header apply button."""

    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "a" and values.get("data-testid") == _WTTJ_BUTTON and values.get("href"):
            self.hrefs.append((values["href"] or "").strip())


def wttj_apply_url(page: str, html: str) -> str:
    """The form's URL in a Welcome to the Jungle job page's HTML (fetched at page).

    It is the href of the header's apply button, else the apply_url of the job in the page's data,
    when it leaves Welcome to the Jungle: the employer's ATS, where applAI clicks nothing more. A
    job whose apply_url is null has its form on the site, at its apply page (_wttj_apply).
    """
    buttons = _ApplyButtons()
    buttons.feed(html)
    buttons.close()
    urls = [urljoin(page, href) for href in buttons.hrefs]
    for script in _SCRIPT.findall(html):
        for value in _WTTJ_APPLY_URL.findall(script):
            try:
                urls.append(json.loads(f'"{value}"'))
            except ValueError:
                continue
    return _manually(next((url for url in urls if _leaves(page, url)), _wttj_apply(page)))


_SCRIPT = re.compile(r"<script[^>]*>(.*?)</script>", re.DOTALL | re.IGNORECASE)
# A key starting with apply or extern and its string value, in a script's JSON, escaped or not.
_DATA_URL = re.compile(r'\\?"(?:apply|extern)\w*\\?"\s*:\s*\\?"(.*?)\\?"', re.IGNORECASE)
_URL = re.compile(r"https?://[^\s\"'<>\\]+")


def _in_page(page: str, html: str) -> str | None:
    """A form's URL the page holds beyond its own link, when its site's rule finds none: the URL
    that a Postuler link of the site wraps (_wrapped), then an apply or extern key of a script's
    data, then a link to a known ATS in the source. Only a URL that leaves the page's site."""
    for href, text in _Links.of(html):
        if _APPLY.search(text) and (url := _wrapped(page, urljoin(page, href))):
            return url
    for script in _SCRIPT.findall(html):
        for value in _DATA_URL.findall(script):
            try:
                url = json.loads(f'"{value}"')
            except ValueError:
                continue
            if _leaves(page, url):
                return url
    for found in _URL.findall(html):
        url = unescape(found)
        if on_ats(url) and urlsplit(url).path.strip("/") and _leaves(page, url):
            return url
    return None


def _wrapped(page: str, link: str) -> str | None:
    """The URL leaving the page's site that a query parameter of a link on the site holds (a
    redirect or tracker), else None."""
    if _leaves(page, link):
        return None
    for values in parse_qs(urlsplit(link).query).values():
        for value in values:
            if _leaves(page, value):
                return value
    return None


def _leaves(page: str, url: str) -> bool:
    """Whether url is an http(s) URL outside the page's site: its last two host labels differ."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    host, own = parts.hostname.rstrip(".").lower(), (urlsplit(page).hostname or "").rstrip(".")
    return host.split(".")[-2:] != own.lower().split(".")[-2:]


def landed(url: str, http: httpx2.Client | None) -> str:
    """The URL a form's url lands on after its HTTP redirects, followed with a GET, as form_url
    does; url itself when it is on an ATS (a Workday or other ATS page may redirect to its
    sign-in), when it did not redirect, when the GET fails, or without http. Redirects done by
    JavaScript are not followed. The extension judges the URL stored, not the one given. A
    redirect that ends on a Welcome to the Jungle job page lands on its apply page (_wttj_apply)."""
    if http is None or on_ats(url):
        return url
    try:
        response = http.get(url)
        response.raise_for_status()
    except (httpx2.HTTPError, httpx2.InvalidURL):
        return url
    if not response.history:
        return url
    final = str(response.url)
    return _wttj_apply(_manually(final)) if urlsplit(final).scheme in ("http", "https") else url


def _wttj_apply(url: str) -> str:
    """A Welcome to the Jungle job page's apply page (the page's URL followed by /apply), where
    its form is; any other URL, the apply page itself among them, as given."""
    if not on_wttj_job(url):
        return url
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path=f"{parts.path.rstrip('/')}/apply"))


def on_wttj_job(url: str) -> bool:
    """Whether url is a Welcome to the Jungle job's page, not its apply page."""
    parts = urlsplit(url)
    return (parts.hostname or "") in WTTJ_HOSTS and bool(_WTTJ_JOB.fullmatch(parts.path))


def _manually(url: str) -> str:
    """A Workday job's apply-manually URL, whatever apply page, query or fragment url had."""
    if not on_workday(url):
        return url
    parts = urlsplit(url)
    job = _APPLY_TAIL.sub("", parts.path.rstrip("/"))
    return urlunsplit((parts.scheme, parts.netloc, f"{job}/apply/applyManually", "", ""))


def on_workday(url: str) -> bool:
    """Whether url is on a Workday host."""
    host = urlsplit(url).hostname or ""
    return any(host == workday or host.endswith(f".{workday}") for workday in WORKDAY_HOSTS)


def on_ats(url: str) -> bool:
    """Whether url is on a known ATS host."""
    host = urlsplit(url).hostname or ""
    return any(host == ats or host.endswith(f".{ats}") for ats in ATS_HOSTS)


def _on_board(url: str) -> bool:
    """Whether url is on an alert board's host: its form page is read here."""
    host = urlsplit(url).hostname or ""
    return any(host == board or host.endswith(f".{board}") for board in BOARD_HOSTS)


class _Links(HTMLParser):
    """A page's links, each with its text and aria-label, in the page's order."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._open: list[str] | None = None  # the text of the link being read

    @classmethod
    def of(cls, html: str) -> list[tuple[str, str]]:
        page = cls()
        page.feed(html)
        page.close()
        return page.links

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "a" and values.get("href"):
            self.links.append((values["href"].strip(), ""))
            self._open = [values.get("aria-label", "")]

    def handle_data(self, data: str) -> None:
        if self._open is not None:
            self._open.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._open is not None:
            href, _ = self.links[-1]
            self.links[-1] = (href, " ".join(self._open))
            self._open = None
