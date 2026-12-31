"""A fake Microsoft (sign-in, Graph, click-tracking redirects) and the alert mails it serves."""

import base64
import email
import email.policy
import hashlib
import json
import re
import time
import unicodedata
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, quote

import httpx2
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner
from applai.models import MailRead, Offer
from applai.watch.mail import Mailbox
from applai.watch.scan import Watch

ALERTS = Path(__file__).parent / "fixtures/alerts"
TENANT = "9188040d-6c67-4c5b-b112-36a304b66dad"  # Microsoft's tenant of personal accounts
CLIENT_ID = "00000000-0000-0000-0000-0000000000a1"
ACCESS_TOKEN, REFRESH_TOKEN = "access-token-of-jeanne", "refresh-token-of-jeanne"
USER_CODE, SIGN_IN_PAGE = "JDPT0000", "https://www.microsoft.com/link"
OFFER_SITE = "jobs.example.org"  # where the fake click-tracking redirects lead
NOW = datetime.now(UTC).replace(microsecond=0)


@dataclass
class Mail:
    id: str
    sender: str
    received: datetime
    html: str  # the body: Graph's text of it when asked for text, as listed here
    subject: str = ""
    name: str = "Alerte"  # the sender's


def _plain(text: str) -> str:
    """As Graph's search compares: without case nor accents, apostrophes as they are."""
    return re.sub(r"[̀-ͯ]", "", unicodedata.normalize("NFKD", text)).lower()


def alert_mail(sender: str, received: datetime = NOW - timedelta(hours=1), id: str = "") -> Mail:
    raw = (ALERTS / f"{sender}.eml").read_bytes()
    message = email.message_from_bytes(raw, policy=email.policy.default)
    body = message.get_body(("html",))  # type: ignore[attr-defined]
    assert body is not None
    address = message["From"].addresses[0].addr_spec
    return Mail(id or f"{sender}-{received:%d%H%M}", address, received, body.get_content())


def _b64(claims: Mapping[str, object]) -> str:
    return base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")


class FakeMicrosoft:
    """Microsoft's sign-in, Graph, and the alerts' click-tracking redirects, as one network."""

    def __init__(self) -> None:
        self.mails: list[Mail] = []
        self.lifetime = 3600  # of an access token, in seconds
        self.refuses_refresh = False
        self.revoked = False
        self.redirects_loop = False  # a click-tracking link that never leads anywhere
        self.offers_by_query = False  # the offer's site tells its offers apart by the query
        self.consent_targets: list[str] | None = None  # Google sends clicks to its consent page
        self.searches: list[str] = []  # the $search of each search of the mailbox
        self.search_failures: list[int | Exception] = []  # what the next searches get instead
        self.search_takes_s = 0.0  # how long each page of a search takes to answer
        self.filters: list[str] = []  # of each listing of the mailbox
        self.listed: list[str] = []  # the id of each mail a listing gave
        self.bodies_read: list[str] = []
        self.logo_requests: list[str] = []
        self.logo_response: tuple[int, bytes, str] = (
            200,
            b"\x89PNG\r\n\x1a\nfictional",
            "image/png",
        )
        self.unique_logos = False  # each logo URL gets its own bytes, as each company's does
        self.scopes_asked: list[str] = []  # by each sign-in
        # The top-level folders, display name: id, after the two every mailbox has.
        self.folders: dict[str, str] = {}
        self.folder_lookups = 0
        self.moves: list[tuple[str, str]] = []  # (message id, folder id) of each move done
        self.move_failures: list[int | Exception] = []  # what the next moves get instead
        self.writes: list[tuple[str, str]] = []  # (method, path) of every non-GET Graph request
        self.forbidden: list[str] = []  # any write other than a move: the fixture fails on it
        self.client = httpx2.Client(transport=httpx2.MockTransport(self._handle))

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "login.microsoftonline.com":
            return self._sign_in(request)
        if request.url.host == "graph.microsoft.com":
            return self._graph(request)
        if request.url.host == "media.licdn.com":
            self.logo_requests.append(str(request.url))
            status, content, ctype = self.logo_response
            if self.unique_logos:
                content += request.url.path.encode()
            return httpx2.Response(status, content=content, headers={"Content-Type": ctype})
        if request.url.host == OFFER_SITE:
            return httpx2.Response(200, text="<h1>Offre</h1>")
        if (request.url.host or "").startswith("consent.google."):
            return httpx2.Response(200, text="<h1>Avant d'accéder à Google</h1>")
        if self.consent_targets is not None and (request.url.host or "").endswith("googleapis.com"):
            where = hashlib.sha256(str(request.url).encode()).hexdigest()[:12]
            target = f"https://www.google.com/search?q=Offre+H%C3%A9ron&udm=8&htidocid={where}"
            self.consent_targets.append(target)
            consent = f"https://consent.google.fr/ml?continue={quote(target, safe='')}&gl=FR&hl=fr"
            return httpx2.Response(302, headers={"Location": consent})
        if self.redirects_loop:
            return httpx2.Response(302, headers={"Location": str(request.url)})
        where = hashlib.sha256(str(request.url).encode()).hexdigest()[:12]
        offer = (
            f"offer?id={where}&utm_source=a" if self.offers_by_query else f"{where}?utm_source=a"
        )
        return httpx2.Response(302, headers={"Location": f"https://{OFFER_SITE}/{offer}"})

    def _sign_in(self, request: httpx2.Request) -> httpx2.Response:
        base = "https://login.microsoftonline.com/consumers"
        path = request.url.path
        if path.endswith("discovery/instance"):
            aliases = ["login.microsoftonline.com", "login.windows.net", "login.microsoft.com"]
            return httpx2.Response(200, json={
                "tenant_discovery_endpoint": f"{base}/v2.0/.well-known/openid-configuration",
                "metadata": [{"preferred_network": aliases[0], "aliases": aliases}],
            })  # fmt: skip
        if path.endswith("openid-configuration"):
            return httpx2.Response(200, json={
                "authorization_endpoint": f"{base}/oauth2/v2.0/authorize",
                "token_endpoint": f"{base}/oauth2/v2.0/token",
                "device_authorization_endpoint": f"{base}/oauth2/v2.0/devicecode",
                "issuer": f"https://login.microsoftonline.com/{TENANT}/v2.0",
            })  # fmt: skip
        if path.endswith("devicecode"):
            self.scopes_asked.append(parse_qs(request.content.decode())["scope"][0])
            message = f"To sign in, open the page {SIGN_IN_PAGE} and enter the code {USER_CODE}."
            return httpx2.Response(200, json={
                "device_code": "device-code", "user_code": USER_CODE, "interval": 0,
                "verification_uri": SIGN_IN_PAGE, "expires_in": 900, "message": message,
            })  # fmt: skip
        grant = parse_qs(request.content.decode())["grant_type"][0]
        if grant == "refresh_token" and self.refuses_refresh:
            return httpx2.Response(400, json={"error": "invalid_grant"})
        now = int(time.time())
        claims = {"aud": CLIENT_ID, "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0",
                  "iat": now, "exp": now + 3600, "oid": "jeanne", "tid": TENANT,
                  "preferred_username": "jeanne.dupont@example.org"}  # fmt: skip
        return httpx2.Response(200, json={
            "token_type": "Bearer", "scope": "Mail.ReadWrite", "expires_in": self.lifetime,
            "access_token": ACCESS_TOKEN, "refresh_token": REFRESH_TOKEN,
            "id_token": f"x.{_b64(claims)}.x", "client_info": _b64({"uid": "j", "utid": TENANT}),
        })  # fmt: skip

    def _graph(self, request: httpx2.Request) -> httpx2.Response:
        if self.revoked or request.headers.get("Authorization") != f"Bearer {ACCESS_TOKEN}":
            return httpx2.Response(401, json={"error": {"code": "InvalidAuthenticationToken"}})
        if request.method != "GET":
            return self._write(request)
        if request.url.path == "/v1.0/me/mailFolders":
            return self._folders(request)
        message_id = request.url.path.removeprefix("/v1.0/me/messages").strip("/")
        if message_id:
            self.bodies_read.append(message_id)
            mail = next(mail for mail in self.mails if mail.id == message_id)
            return httpx2.Response(
                200, json={"body": {"contentType": "html", "content": mail.html}}
            )
        params = request.url.params
        if "$search" in params:
            return self._search(request)
        asked = re.fullmatch(
            r"receivedDateTime ge (\S+) and from/emailAddress/address ne '([^']+)'",
            params["$filter"],
        )
        assert asked is not None, params["$filter"]
        since, left_out = datetime.fromisoformat(asked[1]), asked[2]
        skip = int(params.get("$skip", 0))
        if not skip:
            self.filters.append(params["$filter"])
        mails = sorted(
            (m for m in self.mails if m.received >= since and m.sender != left_out),
            key=lambda m: m.received,
        )
        self.listed += [mail.id for mail in mails[skip : skip + 2]]
        return self._page(request, mails)

    def _search(self, request: httpx2.Request) -> httpx2.Response:
        """The mails that match, newest first, as Graph searched a real personal mailbox (#1551):
        a phrase matches from the start of a word on, the date goes inside the outer quotes, and
        no $filter nor $orderby goes with it."""
        params = request.url.params
        time.sleep(self.search_takes_s)
        if not params.get("$skip"):
            self.searches.append(params["$search"])
        if self.search_failures:
            failure = self.search_failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return httpx2.Response(failure, json={"error": {"code": "ServiceUnavailable"}})
        asked = re.fullmatch(r'"(.+) AND received>=(\d{4}-\d\d-\d\d)"', params["$search"])
        if asked is None or re.search(r'(?<!\\)"', asked[1]) or {"$filter", "$orderby"} & {*params}:
            return httpx2.Response(400, json={"error": {"code": "BadRequest"}})
        terms = [
            re.fullmatch(r'(?:(from|subject):)?(?:\\"(.+)\\"|(\w+))', term)
            for term in asked[1].strip("()").split(" OR ")
        ]

        def matches(mail: Mail) -> bool:
            parts = {"from": f"{mail.name} {mail.sender}", "subject": mail.subject}
            parts[""] = " ".join([*parts.values(), *mail.html.split()])
            return any(
                re.search(rf"(?<!\w){re.escape(_plain(t[2] or t[3]))}", _plain(parts[t[1] or ""]))
                for t in terms
                if t
            )

        since = datetime.fromisoformat(asked[2]).replace(tzinfo=UTC)
        found = [mail for mail in self.mails if mail.received >= since and matches(mail)]
        return self._page(request, sorted(found, key=lambda m: m.received, reverse=True))

    def _page(self, request: httpx2.Request, mails: list[Mail]) -> httpx2.Response:
        """The two mails of the page asked, and the link to the next one."""
        skip = int(request.url.params.get("$skip", 0))
        page: dict[str, object] = {"value": [{
            "id": mail.id, "receivedDateTime": f"{mail.received:%Y-%m-%dT%H:%M:%SZ}",
            "from": {"emailAddress": {"name": mail.name, "address": mail.sender}},
            "subject": mail.subject, "body": {"contentType": "text", "content": mail.html},
        } for mail in mails[skip : skip + 2]]}  # fmt: skip
        if len(mails) > skip + 2:
            page["@odata.nextLink"] = str(request.url.copy_merge_params({"$skip": skip + 2}))
        return httpx2.Response(200, json=page)

    def _folders(self, request: httpx2.Request) -> httpx2.Response:
        """The top-level folders, two a page."""
        skip = int(request.url.params.get("$skip", 0))
        if not skip:
            self.folder_lookups += 1
        folders = {"Boîte de réception": "inbox-id", "Archive": "archive-id", **self.folders}
        listed = [{"id": id, "displayName": name} for name, id in folders.items()]
        page: dict[str, object] = {"value": listed[skip : skip + 2]}
        if len(listed) > skip + 2:
            page["@odata.nextLink"] = str(request.url.copy_merge_params({"$skip": skip + 2}))
        return httpx2.Response(200, json=page)

    def _write(self, request: httpx2.Request) -> httpx2.Response:
        """A move of a listed mail to a top-level folder, by immutable id; anything else is
        refused and recorded as forbidden."""
        path = request.url.path
        self.writes.append((request.method, path))
        moved = re.fullmatch(r"/v1\.0/me/messages/([^/]+)/move", path)
        destination = json.loads(request.content or b"{}").get("destinationId")
        if (
            request.method != "POST"
            or moved is None
            or not any(mail.id == moved[1] for mail in self.mails)
            or destination not in self.folders.values()
            or 'IdType="ImmutableId"' not in request.headers.get("Prefer", "")
        ):
            self.forbidden.append(f"{request.method} {path}")
            return httpx2.Response(405, json={"error": {"code": "ErrorAccessDenied"}})
        if self.move_failures:
            failure = self.move_failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return httpx2.Response(failure, json={"error": {"code": "ServiceUnavailable"}})
        self.moves.append((moved[1], destination))
        return httpx2.Response(201, json={"id": moved[1], "parentFolderId": destination})


@pytest.fixture
def microsoft() -> Iterator[FakeMicrosoft]:
    fake = FakeMicrosoft()
    yield fake
    fake.client.close()
    assert fake.forbidden == []  # applAI never deletes, sends or flags mail (#880)


def signed_in_mailbox(data_dir: Path, microsoft: FakeMicrosoft) -> Mailbox:
    mailbox = Mailbox(data_dir, CLIENT_ID, microsoft.client)
    mailbox.login(lambda _: None)
    return mailbox


def mailbox_watch(
    data_dir: Path, runner: AgentRunner, microsoft: FakeMicrosoft | None = None
) -> Watch:
    """The watch of a candidate signed in to microsoft's mailbox, by default an empty one."""
    microsoft = microsoft or FakeMicrosoft()
    signed_in_mailbox(data_dir, microsoft)
    return Watch(http=microsoft.client, runner=runner, ms_client_id=CLIENT_ID)


def stored_offers(engine: Engine) -> list[Offer]:
    with Session(engine) as session:
        return list(session.scalars(select(Offer).order_by(Offer.id)))


def stored_mail_reads(engine: Engine) -> list[MailRead]:
    with Session(engine) as session:
        return list(session.scalars(select(MailRead).order_by(MailRead.received_at)))
