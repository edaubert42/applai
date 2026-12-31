"""The candidate's Outlook.com mailbox, where the watch reads job alerts.

Access is Microsoft Graph with Mail.ReadWrite, for one write:
applAI moves acknowledgments and sure refusals, the mails confirming an application or declining
it, to the folder of job updates the candidate names (#880, #967), and nothing else. It never
sends, deletes or flags mail. applai mail login signs in once with the device-code flow. MSAL's
token cache, which holds a refresh token, goes to ms_token.json in the data directory, readable by
the candidate only; nothing applAI prints or raises holds a token.

read_alerts() reads the alerts received since the last one read, and records each alert
read, with the error that kept its offers from being read if any. A network failure stops
it before the alert is recorded, so the next run reads that alert again. A tracking link that
leads nowhere is not a network failure: it is recorded as the alert's error, like a layout
the reader does not know, and the alert's other offers are kept.

The other mails, replies, are read from their own last one by applai.watch.replies, which looks
for refusals, acknowledgments, invitations to an interview and exchanges in them. search() finds
those that name a company (applai.offers.company_contact), and records nothing.

GitHub's notifications are neither: Graph leaves them out of every listing, so they are never
downloaded nor recorded.
"""

import os
import re
import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

import httpx2
import msal  # pyright: ignore[reportMissingTypeStubs]
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.database import hold_write_lock
from applai.models import LOCAL_USER_ID, MailRead, Offer
from applai.profile import DATA_DIR_VARIABLE
from applai.text import fold
from applai.watch.alerts import REDIRECTED, SOURCES, AlertError, read_alert
from applai.watch.ats import workday_offer
from applai.watch.match.offer import linkedin_job_id
from applai.watch.page.logos import LOGOS_DIR, download_logo

CLIENT_ID_VARIABLE = "APPLAI_MS_CLIENT_ID"
TOKEN_FILE = "ms_token.json"
AUTHORITY = "https://login.microsoftonline.com/consumers"  # personal accounts: Outlook.com
SCOPES = ["Mail.ReadWrite"]  # to move acknowledgments (Mailbox.move), nothing else
GRAPH = "https://graph.microsoft.com/v1.0"
FIRST_READ = timedelta(days=14)  # how far back the first read goes
ALERT, REPLY = "alert", "reply"  # the kinds of mail read (MailRead.kind)
# Its mails quote any text, a company's name included, and never answer an application.
GITHUB = "notifications@github.com"
# Query parameters that only follow the click, by name or prefix: the rest of a query may say
# which offer it is.
TRACKING_PARAMETERS = {"trk", "trackingid", "refid", "gclid", "fbclid", "mc_cid", "mc_eid"}
TRACKING_PREFIXES = ("utm_",)
REPLY_FIELDS = "id,receivedDateTime,from,subject,body"
# Held while the token cache is read or written: a scan and a company contact's check may overlap,
# and one would read, or leave, half a file.
_TOKENS = threading.Lock()


class MailError(Exception):
    """The mailbox cannot be read."""


class MailAuthError(MailError):
    """No valid sign-in to the mailbox: the candidate must reconnect with applai mail login."""


@dataclass(frozen=True)
class Alert:
    message_id: str
    sender: str
    received_at: datetime  # UTC, without a time zone, as the database keeps it


@dataclass(frozen=True)
class Reply:
    """A mail that is not a job alert: perhaps a company's answer to a sent application."""

    message_id: str
    sender: str
    received_at: datetime  # as Alert's
    subject: str
    text: str  # the body as text, as Graph gives it
    name: str = ""  # the sender's, as the mail shows it


class Mailbox:
    """The mailbox signed in to with client_id, its token cache in data_dir. Graph has timeout
    seconds to answer, else what http gives it. go_on is called before each request to Graph, and
    raises to send none."""

    def __init__(
        self,
        data_dir: Path,
        client_id: str,
        http: httpx2.Client,
        timeout: float | None = None,
        go_on: Callable[[], None] = lambda: None,
    ) -> None:
        self._go_on = go_on
        self._timeout = httpx2.USE_CLIENT_DEFAULT if timeout is None else timeout
        self._data_dir = Path(data_dir)
        self._cache_file = self._data_dir / TOKEN_FILE
        # MSAL has no type hints: its objects and the dicts it returns are Any here.
        self._cache: Any = msal.SerializableTokenCache()
        with _TOKENS:
            if self._cache_file.exists():
                self._cache.deserialize(self._cache_file.read_text())
        self._app: Any = msal.PublicClientApplication(
            client_id, authority=AUTHORITY, token_cache=self._cache, http_client=http
        )
        self._http = http

    @classmethod
    def from_environment(cls, http: httpx2.Client) -> "Mailbox":
        """The mailbox of the data directory and the client id the environment names."""
        values = [os.environ.get(name) for name in (DATA_DIR_VARIABLE, CLIENT_ID_VARIABLE)]
        if not values[0] or not values[1]:
            raise MailError(
                f"Set {DATA_DIR_VARIABLE} to the candidate's data directory and"
                f" {CLIENT_ID_VARIABLE} to applAI's application id at Microsoft."
            )
        return cls(Path(values[0]), values[1], http)

    def login(self, show: Callable[[str], None]) -> None:
        """Sign in with the device-code flow; show() gets Microsoft's code and URL."""
        flow = self._app.initiate_device_flow(scopes=SCOPES)
        if "user_code" not in flow:
            raise MailAuthError(f"Microsoft refused to start the sign-in: {flow.get('error')}.")
        show(flow["message"])
        result = self._app.acquire_token_by_device_flow(flow)
        if "access_token" not in result:
            raise MailAuthError(f"The sign-in did not complete: {result.get('error')}.")
        self._save_cache()

    def alerts(self, since: datetime) -> Iterator[Alert]:
        """The alerts received since then, oldest first; other mails are left unread."""
        for message in self._messages(since, "id,receivedDateTime,from", text=False):
            sender = _sender(message)
            if sender in SOURCES:
                received = datetime.fromisoformat(message["receivedDateTime"])
                yield Alert(message["id"], sender, _utc(received))

    def replies(self, since: datetime) -> Iterator[Reply]:
        """The other mails received since then, drafts and GitHub's notifications aside, oldest
        first, with their text."""
        return _replies(self._messages(since, REPLY_FIELDS, text=True))

    def search(self, terms: Iterable[str], since: datetime) -> Iterator[Reply]:
        """The mails received since that day that match one of the terms, newest first: the
        candidate's own, job alerts, GitHub's notifications and drafts aside, calendar invitations
        with the others. A term is a phrase in double quotes, or one with from: or subject: before
        it, as Graph's $search takes them: accents and case do not matter, apostrophes do."""
        found = " OR ".join(terms).replace('"', r"\"")
        found = f"({found})" if " OR " in found else found
        # The date goes inside the quotes around the whole search: outside them, Graph refuses it.
        search = f'"{found} AND received>={since:%Y-%m-%d}"'
        query = {"$search": search, "$select": REPLY_FIELDS, "$top": "50"}
        aside = {GITHUB} | {str(a.get("username")).lower() for a in self._app.get_accounts()}
        found_mails = _replies(self._pages(query, text=True))
        return (reply for reply in found_mails if reply.sender not in aside)

    def _messages(self, since: datetime, fields: str, text: bool) -> Iterator[dict[str, Any]]:
        params = {
            "$select": fields,
            "$filter": f"receivedDateTime ge {since:%Y-%m-%dT%H:%M:%SZ}"
            f" and from/emailAddress/address ne '{GITHUB}'",
            "$orderby": "receivedDateTime asc",
            "$top": "50",
        }
        return self._pages(params, text)

    def _pages(self, params: dict[str, str] | None, text: bool) -> Iterator[dict[str, Any]]:
        url: str | None = f"{GRAPH}/me/messages"
        while url:
            page = self._graph(url, params, text)
            yield from page["value"]
            url, params = page.get("@odata.nextLink"), None  # the link holds the query

    def html(self, alert: Alert) -> str:
        message = self._graph(f"{GRAPH}/me/messages/{alert.message_id}", {"$select": "body"})
        return message["body"]["content"]

    def folder_id(self, name: str) -> str | None:
        """The id of the top-level folder of that display name, None if there is none."""
        url: str | None = f"{GRAPH}/me/mailFolders"
        params: dict[str, str] | None = {"$select": "id,displayName", "$top": "100"}
        while url:
            page = self._graph(url, params)
            for folder in page["value"]:
                if folder.get("displayName") == name:
                    return str(folder["id"])
            url, params = page.get("@odata.nextLink"), None
        return None

    def move(self, message_id: str, folder_id: str) -> None:
        """Move a mail to a folder, its immutable id kept: the only write applAI makes here."""
        url = f"{GRAPH}/me/messages/{message_id}/move"
        self._graph(url, None, method="POST", body={"destinationId": folder_id})

    def where_leads(self, link: str) -> str:
        """Where a click-tracking link leads, without reading the page it leads to."""
        with self._http.stream("GET", link, follow_redirects=True) as response:
            return str(response.url)

    def download_logo(self, company: str, url: str) -> str | None:
        """The company's logo file in logos/, downloaded from url if not cached yet."""
        return download_logo(self._http, company, [url], self._data_dir / LOGOS_DIR)

    def _graph(
        self, url: str, params: dict[str, str] | None, text: bool = False,
        method: str = "GET", body: dict[str, str] | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        prefer = 'IdType="ImmutableId"'  # an id that stays when the mail is moved
        headers = {
            "Authorization": f"Bearer {self._access_token()}",
            "Prefer": f'{prefer}, outlook.body-content-type="text"' if text else prefer,
        }
        self._go_on()
        response = self._http.request(
            method, url, params=params, headers=headers, json=body, timeout=self._timeout
        )
        if response.status_code == 401:
            raise MailAuthError("Microsoft refused applAI's sign-in: run applai mail login.")
        response.raise_for_status()
        return response.json()

    def _access_token(self) -> str:
        accounts = self._app.get_accounts()
        if not accounts:
            raise MailAuthError("applAI is not signed in to the mailbox: run applai mail login.")
        result = self._app.acquire_token_silent(SCOPES, account=accounts[0])
        if not result or "access_token" not in result:
            raise MailAuthError("The mailbox sign-in has expired: run applai mail login.")
        if self._cache.has_state_changed:
            self._save_cache()
        return str(result["access_token"])

    def _save_cache(self) -> None:
        with _TOKENS:
            descriptor = os.open(self._cache_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "w") as file:
                os.fchmod(descriptor, 0o600)  # O_CREAT sets the mode of a new file only
                file.write(self._cache.serialize())


_GENDER_MARK = re.compile(r"(?: [hfmnxd]){2,}(?= )")  # " h f", " f h n" once folded


@dataclass
class Reading:
    alerts: int = 0
    offers: int = 0
    errors: list[str] = field(default_factory=list[str])  # "sender: error", one per alert


def read_alerts(engine: Engine, mailbox: Mailbox, user_id: int = LOCAL_USER_ID) -> Reading:
    """Record as new offers those listed in the alerts not read yet."""
    reading = Reading()
    with Session(engine) as session:
        last = session.scalar(select(func.max(MailRead.received_at)).where(
            MailRead.user_id == user_id, MailRead.kind == ALERT  # replies are read on their own
        ))  # fmt: skip
        since = last or _utc(datetime.now(UTC)) - FIRST_READ
        read = set(session.scalars(select(MailRead.message_id).where(
            MailRead.user_id == user_id, MailRead.received_at >= since
        )))  # fmt: skip
        known = known_offers(session, user_id)
        for alert in mailbox.alerts(since):
            if alert.message_id in read:
                continue
            source = SOURCES[alert.sender]
            record = MailRead(user_id=user_id, message_id=alert.message_id, sender=alert.sender,
                              received_at=alert.received_at)  # fmt: skip
            problems: list[str] = []
            found: list[Offer] = []
            try:
                offers = read_alert(source, mailbox.html(alert))
            except AlertError as error:
                problems.append(str(error))
                offers = []
            for offer in offers:
                try:
                    link = mailbox.where_leads(offer.link) if source in REDIRECTED else offer.link
                    link = _out_of_consent(link)
                except httpx2.HTTPError as error:  # a redirect loop, a mailto:, a dead domain
                    problems.append(f"a link of {urlsplit(offer.link).netloc}: {_name(error)}")
                    continue
                # The path names the offer in an alert's own links; where a redirect leads, the
                # site is not known, and its query may be what names the offer.
                url = without_tracking(link, whole_query=source not in REDIRECTED)
                keys = offer_keys(url, offer.company, offer.title)
                if not keys & known:
                    known |= keys
                    logo = mailbox.download_logo(offer.company, offer.logo) if offer.logo else None
                    found.append(Offer(
                        user_id=user_id, url=url, title=offer.title, company=offer.company,
                        location=offer.location, contract=offer.contract, source=source,
                        board=offer.board, logo=logo,
                        received_at=alert.received_at,
                    ))  # fmt: skip
            if problems:
                record.error = "; ".join(problems)
                reading.errors.append(f"{alert.sender}: {record.error}")
            hold_write_lock(session)  # another run may have added one of them meanwhile
            stored = known_offers(session, user_id)
            new = [o for o in found if not offer_keys(o.url, o.company, o.title) & stored]
            session.add_all([record, *new])
            session.commit()
            reading.offers += len(new)
            read.add(alert.message_id)
            reading.alerts += 1
    return reading


def known_offers(session: Session, user_id: int) -> set[str]:
    """The offer_keys of the candidate's offers, whatever their site."""
    mine = select(Offer.url, Offer.company, Offer.title).where(Offer.user_id == user_id)
    rows = session.execute(mine)
    return {key for url, company, title in rows for key in offer_keys(url, company, title)}


def offer_keys(url: str, company: str, title: str) -> set[str]:
    """What names an offer, any one shared making two listings one: its URL, its LinkedIn job id
    (watch.match.offer), its Workday requisition (watch.ats), its company and title (same_offer)."""
    keys = (url, linkedin_job_id(url), workday_offer(url), same_offer(company, title))
    return {key for key in keys if key}


def same_offer(company: str, title: str) -> str | None:
    """What makes two listings one offer, whatever the site or the place: the same company and
    the same title, without case, accents or gender marks (H/F). None without a company."""
    return f"{fold(company)}|{title_words(title)}" if fold(company) else None


def title_words(title: str) -> str:
    """A title folded, less its gender marks (H/F)."""
    return _GENDER_MARK.sub("", f" {fold(title)} ").strip()


def _replies(messages: Iterable[dict[str, Any]]) -> Iterator[Reply]:
    """Those of the Graph messages that are neither a job alert nor a draft."""
    for message in messages:
        sender = _sender(message)
        if sender and sender not in SOURCES:
            received = _utc(datetime.fromisoformat(message["receivedDateTime"]))
            body: dict[str, Any] = message.get("body") or {}
            subject, text = message.get("subject") or "", body.get("content") or ""
            name = _sender(message, "name")
            yield Reply(message["id"], sender, received, str(subject), str(text), name)


def _sender(message: dict[str, Any], what: str = "address") -> str:
    """The address a Graph message came from, lowercase, or its sender's name as it is; empty for
    a draft, which has none."""
    sender: dict[str, Any] = message.get("from") or {}
    address: dict[str, Any] = sender.get("emailAddress") or {}
    found = str(address.get(what) or "")
    return found.lower() if what == "address" else found


def http_cause(error: httpx2.HTTPError) -> str:
    """What to say of a failed request: its status or its type, never its message, which holds the
    URL."""
    if isinstance(error, httpx2.HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    return type(error).__name__


def _out_of_consent(link: str) -> str:
    """Where Google's consent page (consent.google.*/ml) sends on, else the link itself."""
    url = urlsplit(link)
    if (url.hostname or "").startswith("consent.google.") and url.path == "/ml":
        return parse_qs(url.query).get("continue", [link])[0]
    return link


def without_tracking(link: str, whole_query: bool) -> str:
    """The link without its fragment and its tracking: the whole query, or only the parameters
    that follow the click."""
    url = urlsplit(link)
    kept = (
        []
        if whole_query
        else [
            (name, value)
            for name, value in parse_qsl(url.query, keep_blank_values=True)
            if name.lower() not in TRACKING_PARAMETERS
            and not name.lower().startswith(TRACKING_PREFIXES)
        ]
    )
    return urlunsplit(url._replace(query=urlencode(kept), fragment=""))


def _name(error: Exception) -> str:
    return type(error).__name__  # a message may hold the link, which may hold a token


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)
