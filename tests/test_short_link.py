"""An offer whose short link lands on a site the extension reads is handed to the extension:
the real scan, database and app, a fake network."""

import json
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import Offer, Scan
from applai.offers.triage import TRIAGE_MODEL
from applai.pipeline.scan import read_new_offer
from applai.profile import load_profile
from applai.watch.scan import Watch

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=ZoneInfo("Europe/Paris"))
EXTENSION = {"Origin": "chrome-extension://kfbcmpgnoaljdhiekfbcmpgnoaljdhie"}
SHORT = "https://easyapply.example.org/r/abc123"
LANDING = "https://www.welcometothejungle.com/fr/companies/pivoine/jobs/data-engineer"
OTHER_LANDING = "https://jobs.example.org/pivoine/data-engineer"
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
}


class Network:
    """Pages by URL, a short link redirecting to its landing page; every request kept."""

    def __init__(self) -> None:
        self.pages: dict[str, tuple[int, str]] = {}
        self.redirects: dict[str, str] = {}
        self.asked: list[str] = []
        self.on_ask: Callable[[], object] = lambda: None  # runs in the reader's thread
        self.client = httpx2.Client(
            transport=httpx2.MockTransport(self._handle), follow_redirects=True
        )

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        self.asked.append(url)
        self.on_ask()
        if url in self.redirects:
            return httpx2.Response(302, headers={"Location": self.redirects[url]})
        status, html = self.pages.get(url, (404, "absent"))
        return httpx2.Response(status, text=html, headers={"Content-Type": "text/html"})

    def watch(self) -> Watch:
        usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
        runner = AgentRunner(FakeBackend([AgentResult(output=CARD, usage=usage)] * 5))
        return Watch(http=self.client, runner=runner, ms_client_id=None)


@pytest.fixture
def network() -> Network:
    net = Network()
    net.redirects[SHORT] = LANDING
    net.pages[LANDING] = (403, "no")
    return net


@pytest.fixture
def engine(candidate_dir: Path) -> Engine:
    return open_database(candidate_dir)


def _add(engine: Engine, url: str, **values: object) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1, url=url, title="Data engineer", company="Pivoine Analytics", **values
        )
        session.add(offer)
        session.flush()
        return offer.id


def _offer(engine: Engine, offer_id: int) -> Offer:
    with Session(engine) as session:
        return session.get_one(Offer, offer_id)


def _scan(data_dir: Path, network: Network) -> tuple[list[str], list[dict[str, object]]]:
    """The offers' errors of one scan by hand and the pages listed for the extension."""
    done = datetime(2026, 11, 20, 9, 31)  # 10:31 in Paris: no scan runs at startup
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        session.add(
            Scan(
                user_id=1, by_hand=False, started_at=done, finished_at=done, new_offers=0, errors=[]
            )
        )
    engine.dispose()
    app = create_app(
        data_dir, frontend_dir=data_dir / "none", watch=network.watch(), clock=lambda: NOON
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/api/scan?force=true").status_code == 202
        app.state.scanner.wait()
        found = client.get("/api/scan").json()["last_scan"]["errors"]
        errors = [error for error in found if error.startswith("Offer ")]
        return errors, client.get("/api/browser/pages", headers=EXTENSION).json()


@pytest.mark.parametrize("status", [403, 200], ids=["refused", "answered"])
def test_a_short_link_landing_on_a_site_the_extension_reads_is_handed_to_it(
    candidate_dir: Path, engine: Engine, network: Network, status: int
):
    network.pages[LANDING] = (status, PAGE)
    offer_id = _add(engine, SHORT)

    errors, pages = _scan(candidate_dir, network)

    offer = _offer(engine, offer_id)
    assert (offer.url, offer.state, offer.detail_error, offer.page_failures) == (
        LANDING,
        "new",
        None,
        0,
    )
    assert offer.description in (None, "")
    assert errors == []
    assert pages == [{"offer_id": offer_id, "url": LANDING, "in_tab": False}]


@pytest.mark.parametrize("duplicate", [False, True], ids=["handed-over", "duplicate"])
def test_an_offer_that_failed_before_loses_its_read_error_when_handed_over(
    candidate_dir: Path, engine: Engine, network: Network, duplicate: bool
):
    network.pages[LANDING] = (403, PAGE)
    if duplicate:
        _add(engine, LANDING)
    offer_id = _add(engine, SHORT, detail_error="HTTP 403")

    errors, _ = _scan(candidate_dir, network)

    assert _offer(engine, offer_id).detail_error is None
    assert errors == []


def test_a_short_link_whose_landing_url_is_another_offers_is_set_aside_as_a_duplicate(
    candidate_dir: Path, engine: Engine, network: Network
):
    other_id = _add(engine, LANDING)
    offer_id = _add(engine, SHORT)

    errors, _ = _scan(candidate_dir, network)

    offer, other = _offer(engine, offer_id), _offer(engine, other_id)
    assert (offer.url, offer.state, offer.screened_rule) == (SHORT, "screened_out", "duplicate")
    assert (other.url, other.state, other.screened_rule) == (LANDING, "new", None)
    assert errors == []


def test_a_redirect_to_a_site_the_extension_does_not_read_changes_nothing(
    candidate_dir: Path, engine: Engine, network: Network
):
    network.redirects[SHORT] = OTHER_LANDING
    network.pages[OTHER_LANDING] = (200, PAGE)
    offer_id = _add(engine, SHORT)

    errors, pages = _scan(candidate_dir, network)

    offer = _offer(engine, offer_id)
    assert (offer.url, offer.state) == (SHORT, "triaged")  # read over HTTP, as before
    assert (errors, pages) == ([], [])


def test_a_redirect_to_a_site_the_extension_does_not_read_and_refuses_still_fails(
    candidate_dir: Path, engine: Engine, network: Network
):
    network.redirects[SHORT] = OTHER_LANDING
    network.pages[OTHER_LANDING] = (403, "no")
    offer_id = _add(engine, SHORT)

    errors, pages = _scan(candidate_dir, network)

    offer = _offer(engine, offer_id)
    assert (offer.url, offer.state, offer.detail_error) == (
        SHORT,
        "new",
        "the page answered HTTP 403",
    )
    assert errors == [f"Offer {offer_id}: its page was not read: the page answered HTTP 403."]
    assert pages == [{"offer_id": offer_id, "url": SHORT, "in_tab": True}]  # test_read_in_tab


def test_a_handed_over_offer_is_not_read_over_http_again_at_the_next_scan(
    candidate_dir: Path, engine: Engine, network: Network
):
    offer_id = _add(engine, SHORT)
    _scan(candidate_dir, network)
    asked = len(network.asked)

    errors, pages = _scan(candidate_dir, network)

    assert len(network.asked) == asked
    assert (errors, pages) == ([], [{"offer_id": offer_id, "url": LANDING, "in_tab": False}])


def test_two_overlapping_scans_redirecting_the_same_offer_leave_it_with_the_landing_url(
    candidate_dir: Path, engine: Engine, network: Network
):
    offer_id = _add(engine, SHORT)
    both = threading.Barrier(2, timeout=10)
    network.on_ask = lambda: both.wait()  # each run has read the short link before either writes
    errors: list[list[str]] = [[], []]
    profile = load_profile(candidate_dir)

    def run(index: int) -> None:
        read_new_offer(engine, candidate_dir, network.watch(), profile, offer_id, errors[index])

    threads = [threading.Thread(target=run, args=(i,)) for i in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    with Session(engine) as session:
        urls = list(session.scalars(select(Offer.url)))
    offer = _offer(engine, offer_id)
    assert (urls, offer.state, offer.detail_error, errors) == ([LANDING], "new", None, [[], []])
