"""An offer whose page answers HTTP 403 to applAI is read by the extension in a tab of the
candidate's Chrome (in_tab), on any https host: the real scan, database and app, a fake network."""

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import Application, Offer, Scan
from applai.offers.closed import check_closed
from applai.offers.triage import TRIAGE_MODEL
from applai.pipeline.scan import read_new_offer
from applai.profile import load_profile
from applai.watch.details import ALERT_ONLY
from applai.watch.scan import Watch

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=ZoneInfo("Europe/Paris"))
EXTENSION = {"Origin": "chrome-extension://kfbcmpgnoaljdhiekfbcmpgnoaljdhie"}
SITE = "https://carrieres.pivoine.example.org/offres/data-engineer"
REFUSED = "the page answered HTTP 403"
POSTING = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "description": "<p>Pivoine Analytics aide les bibliothèques. Python et SQL, à Paris.</p>",
    "hiringOrganization": {"@type": "Organization", "name": "Pivoine Analytics"},
}
PAGE = f'<script type="application/ld+json">{json.dumps(POSTING)}</script>'
CARD = {
    "score": 78,
    "tags": {
        tag: {"text": "Non précisé", "verdict": "?"}
        for tag in ("location", "work_mode", "contract", "experience", "salary")
    },
    "about": "Pivoine Analytics aide les bibliothèques.",
    "mission": ["Construire les pipelines de données", "Écrire du Python et du SQL"],
    "pros": [{"text": "Data engineering", "topic": "job"}],
    "cons": [],
    "fixed_term_months": None,
    "work_mode": None,
    "years_required": None,
    "contract": "cdi",
    "seniority": None,
    "hands_on": None,
    "sells": None,
    "trains": None,
    "ai_core": None,
}
Answer = tuple[int, str] | type[httpx2.TransportError]


class Env:
    """The app on the fictional candidate's data directory; what each URL answers over HTTP (an
    exception class: the request fails so), every URL asked, and a clock a test moves."""

    def __init__(self, root: Path) -> None:
        self.root, self.now, self.asked = root, [NOON], list[str]()
        self.pages: dict[str, Answer] = {SITE: (403, "Forbidden")}
        self.on_ask: Callable[[], object] = lambda: None
        self.http = httpx2.Client(transport=httpx2.MockTransport(self._serve))
        usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
        runner = AgentRunner(FakeBackend([AgentResult(output=CARD, usage=usage)] * 5))
        self.watch = Watch(http=self.http, runner=runner, ms_client_id=None)
        engine = open_database(root)
        done = datetime(2026, 11, 20, 9, 31)  # 10:31 in Paris: no scan runs at startup
        with Session(engine) as session, session.begin():
            session.add(
                Scan(
                    user_id=1,
                    by_hand=False,
                    started_at=done,
                    finished_at=done,
                    new_offers=0,
                    errors=[],
                )
            )
        engine.dispose()
        self.app = create_app(
            root, frontend_dir=root / "none", watch=self.watch, clock=lambda: self.now[0]
        )

    def _serve(self, request: httpx2.Request) -> httpx2.Response:
        self.asked.append(str(request.url))
        self.on_ask()
        answer = self.pages.get(str(request.url), (404, "absent"))
        if isinstance(answer, type):
            raise answer("failed", request=request)
        return httpx2.Response(answer[0], text=answer[1], headers={"Content-Type": "text/html"})

    def offer(self, **values: Any) -> int:
        engine = open_database(self.root)
        with Session(engine) as session, session.begin():
            fields = {
                "user_id": 1,
                "url": SITE,
                "title": "Data engineer",
                "company": "Pivoine Analytics",
                "location": "Paris",
                "contract": "CDI",
            }
            session.add(offer := Offer(**(fields | values)))
            session.flush()
            offer_id = offer.id
        engine.dispose()
        return offer_id

    def stored(self, offer_id: int) -> Offer:
        engine = open_database(self.root)
        with Session(engine) as session:
            offer = session.get_one(Offer, offer_id)
        engine.dispose()
        return offer

    def scan(self, client: TestClient) -> list[str]:
        """One scan by hand, a minute later; the offers' errors it reports."""
        self.now[0] += timedelta(minutes=1)
        assert client.post("/api/scan?force=true").status_code == 202
        self.app.state.scanner.wait()
        errors = client.get("/api/scan").json()["last_scan"]["errors"]
        return [error for error in errors if error.startswith("Offer ")]


@pytest.fixture
def env(candidate_dir: Path) -> Env:
    return Env(candidate_dir)


@pytest.fixture
def client(env: Env) -> Iterator[TestClient]:
    with TestClient(env.app, base_url="http://127.0.0.1") as client:
        yield client


def _pages(client: TestClient) -> list[dict[str, Any]]:
    return client.get("/api/browser/pages", headers=EXTENSION).json()


ORIGINS = [{}, {"origin": "old_workflow", "notion_status": "A postuler ASAP"}]


@pytest.mark.parametrize("origin", ORIGINS, ids=["alert", "old-workflow"])
def test_a_page_refused_with_403_stays_new_and_is_listed_to_read_in_a_tab(
    env: Env, client: TestClient, origin: dict[str, str]
):
    offer_id = env.offer(**origin)

    errors = env.scan(client)

    offer = env.stored(offer_id)
    assert (offer.state, offer.detail_error, offer.page_failures) == ("new", REFUSED, 0)
    assert errors == [f"Offer {offer_id}: its page was not read: {REFUSED}."]
    assert _pages(client) == [{"offer_id": offer_id, "url": SITE, "in_tab": True}]
    restarted = create_app(
        env.root, frontend_dir=env.root / "none", watch=env.watch, clock=lambda: env.now[0]
    )
    with TestClient(restarted, base_url="http://127.0.0.1") as again:  # the flag is the offer's
        assert _pages(again) == [{"offer_id": offer_id, "url": SITE, "in_tab": True}]


def test_the_page_read_in_a_tab_describes_the_offer_and_clears_the_flag(
    env: Env, client: TestClient
):
    offer_id = env.offer()
    env.scan(client)

    sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": PAGE}, headers=EXTENSION)

    assert sent.status_code == 204
    offer = env.stored(offer_id)
    assert (offer.state, offer.detail_error, offer.page_failures) == ("triaged", None, 0)
    assert "bibliothèques" in (offer.description or "")
    assert _pages(client) == []


@pytest.mark.parametrize(
    ("origin", "state"),
    [(ORIGINS[0], "triaged"), (ORIGINS[1], "screened_out")],
    ids=["alert", "old-workflow"],
)
def test_a_tab_that_fails_counts_as_an_extension_failure_until_set_aside_or_described(
    env: Env, client: TestClient, origin: dict[str, str], state: str
):
    offer_id = env.offer(**origin)
    for _ in range(2):
        env.scan(client)
        assert [p["offer_id"] for p in _pages(client)] == [offer_id]
        failed = client.post(f"/api/browser/pages/{offer_id}/failure", json={}, headers=EXTENSION)
        assert failed.status_code == 204
        assert _pages(client) == []  # asked again only after the next scan

    offer = env.stored(offer_id)
    assert (offer.state, offer.page_failures) == (state, 2)
    if state == "triaged":
        assert (offer.description or "").startswith(ALERT_ONLY)
    else:
        assert (offer.screened_rule, offer.detail_error) == (
            "unreadable",
            "the page was not fetched",
        )
    retried = client.post(f"/api/browser/pages/{offer_id}/failure", json={}, headers=EXTENSION)
    assert retried.status_code == 409  # a late retry counts nothing twice
    assert env.stored(offer_id).page_failures == 2


@pytest.mark.parametrize(
    ("answer", "state", "failures"),
    [
        ((404, "gone"), "screened_out", 0),
        ((410, "gone"), "screened_out", 0),
        ((503, "down"), "new", 1),
        (httpx2.ReadTimeout, "new", 1),
    ],
    ids=["404", "410", "503", "timeout"],
)
def test_another_http_failure_is_not_read_in_a_tab_and_counts_as_today(
    env: Env, client: TestClient, answer: Answer, state: str, failures: int
):
    env.pages[SITE] = answer
    offer_id = env.offer(**ORIGINS[1])

    env.scan(client)

    offer = env.stored(offer_id)
    assert (offer.state, offer.page_failures) == (state, failures)
    assert _pages(client) == []


def test_a_scan_refused_while_the_extension_reads_the_page_keeps_the_extensions_read(
    env: Env, client: TestClient
):
    offer_id = env.offer(detail_error=REFUSED)
    assert [p["in_tab"] for p in _pages(client)] == [True]

    def extension_reads() -> None:
        env.on_ask = lambda: None  # once: the read below asks for the logo too
        sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": PAGE}, headers=EXTENSION)
        assert sent.status_code == 204

    env.on_ask = extension_reads  # the scan's HTTP read is in flight as the tab's page comes in
    errors: list[str] = []
    engine = open_database(env.root)
    read_new_offer(engine, env.root, env.watch, load_profile(env.root), offer_id, errors)
    engine.dispose()

    offer = env.stored(offer_id)
    assert (offer.state, offer.detail_error) == ("triaged", None)
    assert "bibliothèques" in (offer.description or "")
    assert errors == []


CLOSED_PAGE = "<main>Pivoine Analytics recrute. Cette offre a expiré.</main>"
CONSENT_WALL = "<main><h1>Avant d'accéder à Google</h1></main>"
LESJEUDIS = "https://lesjeudis.com/offers/0a1b2c3d-0000-4000-8000-000000000002"
LESJEUDIS_API = "https://api.lesjeudis.com/api/v1/offers/0a1b2c3d-0000-4000-8000-000000000002"


def _waiting(env: Env, state: str) -> int:
    """An offer read once already, with its application when accepted."""
    offer_id = env.offer(state=state)
    if state != "accepted":
        return offer_id
    engine = open_database(env.root)
    with Session(engine) as session, session.begin():
        session.add(Application(user_id=1, offer_id=offer_id, state="created"))
    engine.dispose()
    return offer_id


def _send(client: TestClient, offer_id: int, html: str) -> int:
    path = f"/api/browser/pages/{offer_id}"
    return client.post(path, json={"html": html}, headers=EXTENSION).status_code


def _fail(client: TestClient, offer_id: int) -> int:
    path = f"/api/browser/pages/{offer_id}/failure"
    return client.post(path, json={}, headers=EXTENSION).status_code


@pytest.mark.parametrize("state", ["triaged", "later", "accepted"])
def test_a_closing_check_refused_with_403_is_left_to_a_tab_and_is_no_error_of_the_scan(
    env: Env, client: TestClient, state: str
):
    offer_id = _waiting(env, state)

    for _ in range(2):  # Chrome is closed meanwhile: the page still waits for it
        assert env.scan(client) == []
        assert _pages(client) == [{"offer_id": offer_id, "url": SITE, "in_tab": True}]
        assert env.asked == [SITE]
    offer = env.stored(offer_id)  # the refusal stays on the offer, which is not said checked
    assert (offer.state, offer.detail_error, offer.closed_checked_at) == (state, REFUSED, None)


def test_a_waiting_offer_a_tab_reads_as_open_is_checked_again_a_day_later(
    env: Env, client: TestClient
):
    offer_id = env.offer(state="triaged")
    env.scan(client)

    assert _send(client, offer_id, PAGE) == 204

    offer = env.stored(offer_id)
    assert (offer.state, offer.detail_error, offer.closed_at) == ("triaged", None, None)
    assert (env.scan(client), _pages(client), env.asked) == ([], [], [SITE])
    env.now[0] += timedelta(hours=25)
    assert (env.scan(client), env.asked) == ([], [SITE, SITE])
    assert [page["offer_id"] for page in _pages(client)] == [offer_id]


@pytest.mark.parametrize(("state", "after"), [("triaged", "screened_out"), ("accepted",) * 2])
def test_a_waiting_offer_a_tab_reads_as_closed_is_closed_once(
    env: Env, client: TestClient, state: str, after: str
):
    offer_id = _waiting(env, state)
    env.scan(client)

    assert _send(client, offer_id, CLOSED_PAGE) == 204

    offer = env.stored(offer_id)
    assert offer.closed_at is not None
    assert (offer.state, offer.detail_error) == (after, None)
    assert _send(client, offer_id, CLOSED_PAGE) == 409
    env.now[0] += timedelta(hours=25)
    assert (env.scan(client), _pages(client), env.asked) == ([], [], [SITE])


@pytest.mark.parametrize(
    ("html", "error"),
    [
        (None, "the page was not fetched"),  # the tab ended off the offer, for example
        ("", "the page has no text"),
        (CONSENT_WALL, "Google's consent page, not the offer"),
    ],
    ids=["not-fetched", "empty", "consent-wall"],
)
def test_a_closing_check_a_tab_cannot_read_is_recorded_and_asked_again_a_day_later(
    env: Env, client: TestClient, html: str | None, error: str
):
    def send() -> int:
        return _fail(client, offer_id) if html is None else _send(client, offer_id, html)

    offer_id = env.offer(state="triaged")
    env.scan(client)

    assert send() == 204

    offer = env.stored(offer_id)
    assert (offer.state, offer.detail_error) == ("triaged", error)
    assert offer.closed_at is None
    assert send() == 409
    assert (env.scan(client), _pages(client), env.asked) == ([], [], [SITE])
    env.now[0] += timedelta(hours=25)
    assert (env.scan(client), env.asked) == ([], [SITE, SITE])
    assert [page["offer_id"] for page in _pages(client)] == [offer_id]


@pytest.mark.parametrize(
    ("url", "refused"),
    [(SITE.replace("https:", "http:"), None), (LESJEUDIS, LESJEUDIS_API)],
    ids=["not-https", "only-its-api-says-closed"],
)
def test_a_closing_check_no_tab_can_do_stays_an_error_of_the_scan(
    env: Env, client: TestClient, url: str, refused: str | None
):
    env.pages[refused or url] = (403, "Forbidden")
    offer_id = env.offer(url=url, state="triaged")

    for _ in range(2):
        assert env.scan(client) == [f"Offer {offer_id}: its page was not read: {REFUSED}."]
        assert _pages(client) == []


def test_a_page_sent_while_a_scan_checks_the_offer_is_refused_and_asked_for_after(
    env: Env, client: TestClient
):
    offer_id = env.offer(state="triaged")
    sent: list[int] = []
    env.on_ask = lambda: sent.append(_send(client, offer_id, CLOSED_PAGE))

    engine = open_database(env.root)
    errors = check_closed(engine, env.http, NOON.astimezone(UTC).replace(tzinfo=None))
    engine.dispose()

    assert (sent, errors) == ([409], [])
    assert [page["offer_id"] for page in _pages(client)] == [offer_id]
    assert env.stored(offer_id).closed_at is None
