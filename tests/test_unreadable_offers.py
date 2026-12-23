"""An old workflow offer whose page cannot be read is set aside after MAX_PAGE_FAILURES failures,
and an archived one is never read: the real scan, database and app, a fake network."""

import json
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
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
SITE = "https://jobs.example.org/pivoine-analytics"
TO_DO = "A postuler ASAP"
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


class Network:
    """Pages by URL: (status, html), or None for a connection that fails; every request kept."""

    def __init__(self) -> None:
        self.pages: dict[str, tuple[int, str] | None] = {}
        self.asked: list[str] = []
        self.on_ask: Callable[[], object] = lambda: None  # runs in the reader's thread
        self.client = httpx2.Client(transport=httpx2.MockTransport(self._handle))

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        self.asked.append(url)
        self.on_ask()
        page = self.pages.get(url, (404, "absent"))
        if page is None:
            raise httpx2.ConnectError("refused", request=request)
        return httpx2.Response(page[0], text=page[1], headers={"Content-Type": "text/html"})

    def watch(self) -> Watch:
        usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
        runner = AgentRunner(FakeBackend([AgentResult(output=CARD, usage=usage)] * 5))
        return Watch(http=self.client, runner=runner, ms_client_id=None)


@pytest.fixture
def network() -> Network:
    return Network()


@pytest.fixture
def engine(profiled_dir: Path) -> Engine:
    return open_database(profiled_dir)


def _old_offer(
    engine: Engine, slug: str, status: str | None = TO_DO, url: str | None = None
) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url=url or f"{SITE}/{slug}",
            title="Ingénieur IA (H/F)",
            company="Pivoine Analytics",
            origin="old_workflow",
            notion_status=status,
        )
        session.add(offer)
        session.flush()
        return offer.id


def _offer(engine: Engine, offer_id: int) -> Offer:
    with Session(engine) as session:
        return session.get_one(Offer, offer_id)


def _scans(data_dir: Path, network: Network, times: int) -> tuple[list[list[str]], list[Any]]:
    """The offers' errors of `times` scans by hand, and the review's screened-out cards."""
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
    errors: list[list[str]] = []
    with TestClient(app, base_url="http://127.0.0.1") as client:
        for _ in range(times):
            assert client.post("/api/scan?force=true").status_code == 202
            app.state.scanner.wait()
            found = client.get("/api/scan").json()["last_scan"]["errors"]
            errors.append([error for error in found if error.startswith("Offer ")])
        return errors, client.get("/api/review", params={"view": "screened_out"}).json()


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        ((503, "down"), "the page answered HTTP 503"),  # a 403 is read in a tab: test_read_in_tab
        (None, "the page could not be read: ConnectError"),
    ],
    ids=["503", "connect-error"],
)
def test_an_old_workflow_page_that_fails_twice_is_set_aside_and_not_read_again(
    profiled_dir: Path,
    engine: Engine,
    network: Network,
    failure: tuple[int, str] | None,
    error: str,
):
    offer_id = _old_offer(engine, "ingenieur-ia")
    network.pages[f"{SITE}/ingenieur-ia"] = failure

    errors, cards = _scans(profiled_dir, network, 3)

    offer = _offer(engine, offer_id)
    assert (offer.state, offer.screened_rule, offer.detail_error) == (
        "screened_out",
        "unreadable",
        error,
    )
    assert [bool(e) for e in errors] == [True, True, False]  # no error at the third scan
    assert len(network.asked) == 2
    assert [(c["id"], c["rule"], c["rule_error"]) for c in cards] == [
        (offer_id, "unreadable", error)
    ]


def test_a_page_that_failed_once_and_then_reads_is_described_with_its_count_reset(
    profiled_dir: Path, engine: Engine, network: Network
):
    offer_id = _old_offer(engine, "ingenieur-ia")
    network.pages[f"{SITE}/ingenieur-ia"] = (503, "down")
    _scans(profiled_dir, network, 1)
    assert (_offer(engine, offer_id).state, _offer(engine, offer_id).page_failures) == ("new", 1)

    network.pages[f"{SITE}/ingenieur-ia"] = (200, PAGE)
    errors, _ = _scans(profiled_dir, network, 1)

    offer = _offer(engine, offer_id)
    assert (offer.state, offer.page_failures, offer.detail_error) == ("triaged", 0, None)
    assert errors == [[]]


@pytest.mark.parametrize("url", ["notion://pivoine-analytics/ingenieur-ia", "ingenieur-ia", ""])
def test_an_old_workflow_offer_without_an_http_url_is_set_aside_at_once(
    profiled_dir: Path, engine: Engine, network: Network, url: str
):
    offer_id = _old_offer(engine, "x", url=url or "https://jobs.example.org/")
    with Session(engine) as session, session.begin():
        session.get_one(Offer, offer_id).url = url
    errors: list[str] = []

    read_new_offer(
        engine, profiled_dir, network.watch(), load_profile(profiled_dir), offer_id, errors
    )

    offer = _offer(engine, offer_id)
    assert (offer.state, offer.screened_rule) == ("screened_out", "unreadable")
    assert "http" in (offer.detail_error or "")
    assert not any("ValueError" in error for error in errors)
    assert network.asked == []


def test_two_overlapping_scans_that_each_fail_a_page_lose_neither_failure(
    profiled_dir: Path, engine: Engine, network: Network
):
    offer_id = _old_offer(engine, "ingenieur-ia")
    network.pages[f"{SITE}/ingenieur-ia"] = (503, "down")
    both = threading.Barrier(2, timeout=10)  # each reads the offer, then both fail together
    network.on_ask = both.wait
    profile = load_profile(profiled_dir)
    errors: list[list[str]] = [[], []]

    def scan(n: int) -> None:
        read_new_offer(engine, profiled_dir, network.watch(), profile, offer_id, errors[n])

    runs = [threading.Thread(target=scan, args=(n,)) for n in (0, 1)]
    for run in runs:
        run.start()
    for run in runs:
        run.join()

    offer = _offer(engine, offer_id)
    assert (offer.page_failures, offer.state, offer.screened_rule) == (
        2,
        "screened_out",
        "unreadable",
    )


def test_an_old_workflow_offer_with_an_archived_status_is_not_read_and_reports_no_error(
    profiled_dir: Path, engine: Engine, network: Network
):
    (profiled_dir / "notion.yaml").write_text(
        'database_id: "11111111111111111111111111111111"\n'
        "properties: {url: Lien, title: Poste, company: Entreprise, status: Statut}\n"
        "archived_statuses: [Abandonnée]\n"
    )
    archived = _old_offer(engine, "archivee", "Abandonnée")
    to_do = _old_offer(engine, "ingenieur-ia")
    network.pages[f"{SITE}/ingenieur-ia"] = (200, PAGE)

    errors, _ = _scans(profiled_dir, network, 1)

    assert errors == [[]]
    assert (_offer(engine, archived).state, _offer(engine, to_do).state) == ("new", "triaged")
    assert f"{SITE}/archivee" not in network.asked
