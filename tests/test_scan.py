"""The scan, through the real app: a fake clock, a fake network, a fake agent backend."""

import json
import shlex
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from zoneinfo import ZoneInfo

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_notion import NOTION_YAML, FakeNotion
from test_notion import _row as notion_row  # pyright: ignore[reportPrivateUsage]

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import Application, LinkedInRead, Offer, OfferState, Scan
from applai.offers.triage import AGENT as TRIAGE_AGENT
from applai.offers.triage import TRIAGE_MODEL
from applai.orchestrator import Actor, move
from applai.watch.linkedin import COMMAND_VARIABLE, MAX_READS_PER_DAY
from applai.watch.scan import Scanner, Watch

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
PARIS = ZoneInfo("Europe/Paris")
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=PARIS)
SITE = "https://jobs.example.org/pivoine-analytics"
LINKEDIN_SERVER = Path(__file__).parent / "fixtures" / "linkedin_mcp_server.py"
POSTING = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "description": "<p>Pivoine Analytics aide les bibliothèques. Python et SQL, à Paris.</p>",
    "hiringOrganization": {"@type": "Organization", "name": "Pivoine Analytics"},
}
CARD = {
    "score": 78,
    "tags": {tag: {"text": "Non précisé", "verdict": "?"}
             for tag in ("location", "work_mode", "contract", "experience", "salary")},
    "about": "Pivoine Analytics aide les bibliothèques.",
    "mission": ["Construire les pipelines de données", "Écrire du Python et du SQL"],
    "pros": [{"text": "Data engineering", "topic": "job"}],
    "cons": [],
    "fixed_term_months": None, "work_mode": None, "years_required": None, "contract": "cdi",
    "seniority": None, "hands_on": None, "sells": None, "trains": None,
}  # fmt: skip


class Clock:
    """The time the app sees, moved by the test, and by the scan's waits instead of sleeping."""

    def __init__(self, now: datetime) -> None:
        self.now = now
        self.slept: list[float] = []
        self.on_sleep: Callable[[], None] = lambda: None  # runs in the scan's thread

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.on_sleep()
        self.slept.append(seconds)
        self.now += timedelta(seconds=seconds)


class Network:
    """Offer pages; a page in held waits for release once the scan has reached it."""

    def __init__(self) -> None:
        self.pages: dict[str, tuple[int, str]] = {}
        self.held: set[str] = set()
        self.reached, self.release = threading.Event(), threading.Event()
        self.client = httpx2.Client(transport=httpx2.MockTransport(self._handle))

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url in self.held:
            self.reached.set()
            assert self.release.wait(10)
        status, html = self.pages.get(url, (404, "absent"))
        return httpx2.Response(status, text=html, headers={"Content-Type": "text/html"})


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)


def _seed(data_dir: Path, *rows: Scan | Offer | LinkedInRead | Application) -> list[int]:
    engine = open_database(data_dir)
    with Session(engine) as session:
        session.add_all(rows)
        session.commit()
        ids = [row.id for row in rows]
    engine.dispose()
    return ids


def _scan(started: datetime, errors: list[str] | None = None) -> Scan:
    return Scan(user_id=1, by_hand=False, started_at=_utc(started),
                finished_at=_utc(started + timedelta(minutes=5)), new_offers=0,
                errors=errors or [])  # fmt: skip


def _offer(slug: str) -> Offer:
    return Offer(user_id=1, url=f"{SITE}/{slug}", title="Data engineer",
                 company="Pivoine Analytics")  # fmt: skip


def _linkedin_offer(job_id: str) -> Offer:
    url = f"https://www.linkedin.com/comm/jobs/view/{job_id}/?trackingId=x"
    return Offer(user_id=1, url=url, title="Data engineer", company="Pivoine Analytics")


def _states(data_dir: Path) -> dict[int, str]:
    engine = open_database(data_dir)
    with Session(engine) as session:
        states = {offer.id: offer.state for offer in session.scalars(select(Offer))}
    engine.dispose()
    return states


def _serve_linkedin(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, jobs: dict[str, object]
) -> Path:
    """Point APPLAI_LINKEDIN_MCP at the fictional server; return the file of its tool calls."""
    jobs_file, calls_file = data_dir / "jobs.json", data_dir / "calls.jsonl"
    jobs_file.write_text(json.dumps(jobs))
    args = [sys.executable, str(LINKEDIN_SERVER), str(jobs_file), str(calls_file)]
    monkeypatch.setenv(COMMAND_VARIABLE, shlex.join(args))
    return calls_file


def _calls(calls_file: Path) -> list[str]:
    """The job ids the fictional LinkedIn server was asked for, in order."""
    if not calls_file.exists():
        return []
    return [json.loads(line)["arguments"]["job_id"] for line in calls_file.read_text().splitlines()]


def _reads(data_dir: Path) -> list[datetime]:
    engine = open_database(data_dir)
    with Session(engine) as session:
        reads = list(session.scalars(select(LinkedInRead.read_at).order_by(LinkedInRead.id)))
    engine.dispose()
    return reads


def _write_now(data_dir: Path) -> None:
    """Take the database's write lock at once: fails while another connection holds it."""
    connection = sqlite3.connect(data_dir / "applai.db", timeout=0)
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.rollback()
    finally:
        connection.close()


def _scans(data_dir: Path) -> list[Scan]:
    engine = open_database(data_dir)
    with Session(engine) as session:
        scans = list(session.scalars(select(Scan).order_by(Scan.id)))
    engine.dispose()
    return scans


def _scanner(client: TestClient) -> Scanner:
    return cast(FastAPI, client.app).state.scanner


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_profile_without_cv_sources(tmp_path)
    return tmp_path


@pytest.fixture
def network() -> Network:
    return Network()


@pytest.fixture
def clock() -> Clock:
    return Clock(NOON)


@pytest.fixture
def cards() -> int:
    """How many Triage cards the agent backend has: a test parametrizes it for more."""
    return 1


@pytest.fixture
def backend(cards: int) -> FakeBackend:
    usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
    return FakeBackend([AgentResult(output=CARD, usage=usage)] * cards)


@pytest.fixture
def app(data_dir: Path, network: Network, clock: Clock, backend: FakeBackend) -> Iterator[FastAPI]:
    """The app, not started: a test seeds the database first, then starts it."""
    watch = Watch(
        http=network.client, runner=AgentRunner(backend), ms_client_id=None, sleep=clock.sleep
    )
    yield create_app(data_dir, frontend_dir=data_dir / "no-frontend", watch=watch, clock=clock)


@pytest.mark.parametrize("cut_off", [False, True], ids=["yesterday", "cut-off-by-a-stop"])
def test_at_startup_after_a_missed_slot_one_scan_runs(data_dir: Path, app: FastAPI, cut_off: bool):
    last = _scan(datetime(2026, 11, 20 if cut_off else 19, 10, 35, tzinfo=PARIS))
    last.finished_at = None if cut_off else last.finished_at  # applAI stopped during it
    _seed(data_dir, last)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()

    scans = _scans(data_dir)
    assert len(scans) == 2
    assert scans[1].started_at == _utc(NOON)
    assert scans[1].finished_at is not None


def test_at_startup_a_scan_of_08_31_no_longer_counts_for_the_10_30_slot(
    data_dir: Path, app: FastAPI
):
    _seed(data_dir, _scan(datetime(2026, 11, 20, 8, 31, tzinfo=PARIS)))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()

    assert len(_scans(data_dir)) == 2


def test_at_startup_after_a_slot_already_done_no_scan_runs(data_dir: Path, app: FastAPI):
    _seed(data_dir, _scan(datetime(2026, 11, 20, 10, 31, tzinfo=PARIS)))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        assert client.get("/api/scan").json()["running"] is False

    assert len(_scans(data_dir)) == 1


def test_a_scan_by_hand_10_minutes_after_a_clean_scan_is_refused_with_the_time_left(
    data_dir: Path, app: FastAPI
):
    _seed(data_dir, _scan(NOON - timedelta(minutes=15)))  # ended at 11:50

    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post("/api/scan")

    assert response.status_code == 429
    assert "20 minutes" in response.json()["detail"]
    assert response.headers["Retry-After"] == "1200"
    assert len(_scans(data_dir)) == 1


def test_right_after_a_clean_scan_the_status_gives_the_seconds_before_a_manual_scan(
    data_dir: Path, app: FastAPI, clock: Clock
):
    _seed(data_dir, _scan(NOON - timedelta(minutes=15)))  # ended at 11:50

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        in_20_minutes = client.get("/api/scan").json()["manual_scan_in_s"]
        clock.now = NOON + timedelta(minutes=20, seconds=1)
        over = client.get("/api/scan").json()["manual_scan_in_s"]

    assert (in_20_minutes, over) == (1200, None)


def test_after_a_scan_with_errors_the_status_allows_a_manual_scan_now(data_dir: Path, app: FastAPI):
    _seed(data_dir, _scan(NOON - timedelta(minutes=15), ["Outlook connection expired."]))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        status = client.get("/api/scan").json()

    assert status["manual_scan_in_s"] is None


def test_a_scan_by_hand_after_a_scan_with_an_error_starts(data_dir: Path, app: FastAPI):
    _seed(data_dir, _scan(NOON - timedelta(minutes=15), ["Outlook connection expired."]))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post("/api/scan")
        _scanner(client).wait()

    assert response.status_code == 202
    scans = _scans(data_dir)
    assert [scan.id for scan in scans] == [1, response.json()["scan_id"]]
    assert scans[1].by_hand and scans[1].finished_at is not None


def test_a_scan_by_hand_posted_from_another_site_is_refused(data_dir: Path, app: FastAPI):
    _seed(data_dir, _scan(NOON - timedelta(minutes=15), ["Outlook connection expired."]))

    with TestClient(app, base_url="http://localhost:8000") as client:
        response = client.post("/api/scan", headers={"Origin": "https://evil.example"})
        _scanner(client).wait()

    assert response.status_code == 403
    assert len(_scans(data_dir)) == 1


def test_a_second_scan_is_refused_while_one_runs(data_dir: Path, network: Network, app: FastAPI):
    _seed(data_dir, _offer("data-engineer"))
    network.held.add(f"{SITE}/data-engineer")

    with TestClient(
        app, base_url="http://127.0.0.1"
    ) as client:  # the startup scan reaches the offer's page and waits
        assert network.reached.wait(10)
        refused = client.post("/api/scan")
        running = client.get("/api/scan").json()["running"]
        ticked = _scanner(client).tick()
        network.release.set()
        _scanner(client).wait()

    assert refused.status_code == 409
    assert refused.json()["detail"] == "A scan is running."
    assert running is True
    assert ticked is None
    assert len(_scans(data_dir)) == 1


def test_a_forced_scan_by_hand_starts_10_minutes_after_a_clean_scan(data_dir: Path, app: FastAPI):
    _seed(data_dir, _scan(NOON - timedelta(minutes=15)))  # ended at 11:50

    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post("/api/scan?force=true")
        _scanner(client).wait()

    assert response.status_code == 202
    assert len(_scans(data_dir)) == 2


def test_a_forced_scan_is_refused_while_one_runs(data_dir: Path, network: Network, app: FastAPI):
    _seed(data_dir, _offer("data-engineer"))
    network.held.add(f"{SITE}/data-engineer")

    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert network.reached.wait(10)  # the startup scan waits on the offer's page
        refused = client.post("/api/scan?force=true")
        network.release.set()
        _scanner(client).wait()

    assert refused.status_code == 409
    assert len(_scans(data_dir)) == 1


def test_each_steps_error_is_recorded_and_returned_and_the_other_offers_go_on(
    data_dir: Path, network: Network, app: FastAPI
):
    page = f'<script type="application/ld+json">{json.dumps(POSTING)}</script>'
    network.pages[f"{SITE}/broken"] = (500, "error")
    network.pages[f"{SITE}/data-engineer"] = (200, page)
    broken, kept = _seed(data_dir, _offer("broken"), _offer("data-engineer"))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        status = client.get("/api/scan").json()

    errors = [
        "Outlook is not set up: set APPLAI_MS_CLIENT_ID, then run applai mail login.",
        f"Offer {broken}: its page was not read: the page answered HTTP 500.",
    ]
    assert _scans(data_dir)[0].errors == errors
    assert status["last_scan"]["errors"] == errors
    assert status["last_scan"]["new_offers"] == 0
    assert status["last_scan"]["started_at"] == "2026-11-20T11:00:00Z"
    engine = open_database(data_dir)
    with Session(engine) as session:
        states = {offer.id: offer.state for offer in session.scalars(select(Offer))}
    engine.dispose()
    assert states == {broken: "new", kept: "triaged"}


def test_a_new_offer_whose_page_the_site_took_down_is_set_aside_as_closed_without_error(
    data_dir: Path, network: Network, app: FastAPI
):
    network.pages[f"{SITE}/gone"] = (410, "gone")
    absent, gone = _seed(data_dir, _offer("absent"), _offer("gone"))  # absent: HTTP 404

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        errors = client.get("/api/scan").json()["last_scan"]["errors"]

    assert not any(error.startswith("Offer ") for error in errors)
    engine = open_database(data_dir)
    with Session(engine) as session:
        offers = [session.get_one(Offer, offer_id) for offer_id in (absent, gone)]
        assert [(o.state, o.screened_rule, o.detail_error) for o in offers] == [
            ("screened_out", "closed", None)
        ] * 2
    engine.dispose()


def test_a_taken_down_offer_another_reader_described_meanwhile_is_left_to_it(
    data_dir: Path, network: Network, app: FastAPI
):
    (offer_id,) = _seed(data_dir, _offer("gone"))  # HTTP 404
    network.held.add(f"{SITE}/gone")

    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert network.reached.wait(10)
        engine = open_database(data_dir)
        with Session(engine) as session, session.begin():  # the extension's page came first
            move(session, session.get_one(Offer, offer_id), OfferState.DESCRIBED, Actor.WATCH)
        engine.dispose()
        network.release.set()
        _scanner(client).wait()
        errors = client.get("/api/scan").json()["last_scan"]["errors"]

    assert not any(error.startswith("The scan stopped") for error in errors)
    assert _states(data_dir)[offer_id] in ("described", "triaged")


def test_a_triage_error_is_recorded_and_the_other_offers_go_on(
    data_dir: Path, network: Network, app: FastAPI
):
    page = f'<script type="application/ld+json">{json.dumps(POSTING)}</script>'
    network.pages[f"{SITE}/first"] = (200, page)
    network.pages[f"{SITE}/second"] = (200, page)
    first, second = _seed(data_dir, _offer("first"), _offer("second"))  # one card is scripted

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        status = client.get("/api/scan").json()

    errors = status["last_scan"]["errors"]
    assert len(errors) == 2  # Outlook is not set up, and the second offer's triage
    assert errors[1].startswith(f"Offer {second} was not triaged: ")
    assert _scans(data_dir)[0].errors == errors
    engine = open_database(data_dir)
    with Session(engine) as session:
        states = {offer.id: offer.state for offer in session.scalars(select(Offer))}
    engine.dispose()
    assert states == {first: "triaged", second: "described"}


def test_the_slots_follow_the_clock_given_without_sleeping(
    data_dir: Path, clock: Clock, app: FastAPI
):
    clock.now = datetime(2026, 11, 20, 10, 0, tzinfo=PARIS)
    _seed(data_dir, _scan(datetime(2026, 11, 19, 17, 31, tzinfo=PARIS)))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/scan").json()["next_slot"] == "2026-11-20T10:30:00+01:00"
        assert _scanner(client).tick() is None  # 10:30 has not come yet
        clock.now = datetime(2026, 11, 20, 10, 30, tzinfo=PARIS)
        assert _scanner(client).tick() == 2
        _scanner(client).wait()
        clock.now = datetime(2026, 11, 20, 10, 45, tzinfo=PARIS)
        assert _scanner(client).tick() is None  # 10:30 is done
        assert client.get("/api/scan").json()["next_slot"] == "2026-11-20T17:30:00+01:00"

    assert len(_scans(data_dir)) == 2


def test_the_status_gives_the_linkedin_reads_of_the_day_and_their_limit(app: FastAPI):
    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        status = client.get("/api/scan").json()

    assert (status["linkedin_reads_today"], status["linkedin_reads_per_day"]) == (0, 50)


def test_the_status_counts_the_offers_of_the_last_24_hours_by_source_and_by_hand(
    data_dir: Path, app: FastAPI
):
    def created(slug: str, hours: int, **fields: str) -> Offer:
        offer = _offer(slug)
        offer.state = "triaged"
        offer.created_at = _utc(NOON - timedelta(hours=hours))
        for name, value in fields.items():
            setattr(offer, name, value)
        return offer

    _seed(
        data_dir,
        _scan(NOON - timedelta(minutes=30)),  # a scan just ended: none starts
        created("a", 1, source="alert_linkedin"),
        created("b", 23, source="alert_linkedin"),
        created("c", 25, source="alert_linkedin"),
        created("d", 2, origin="manual"),
        created("e", 26, origin="manual"),
    )

    with TestClient(app, base_url="http://127.0.0.1") as client:
        status = client.get("/api/scan").json()

    assert status["last_24h"] == {"alert_linkedin": 2, "manual": 1}


def test_a_scan_reads_a_linkedin_offer_through_the_server_and_triage_takes_it(
    data_dir: Path, app: FastAPI, monkeypatch: pytest.MonkeyPatch
):
    posting = "Pivoine Analytics aide les bibliothèques. Python et SQL, à Paris."
    calls = _serve_linkedin(
        data_dir, monkeypatch, {"4000000001": {"sections": {"job_posting": posting}}}
    )
    (offer_id,) = _seed(data_dir, _linkedin_offer("4000000001"))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        status = client.get("/api/scan").json()

    assert _states(data_dir) == {offer_id: "triaged"}
    assert [json.loads(line)["tool"] for line in calls.read_text().splitlines()] == [
        "get_job_details"
    ]
    assert status["last_scan"]["errors"] == [
        "Outlook is not set up: set APPLAI_MS_CLIENT_ID, then run applai mail login."
    ]
    assert status["linkedin_reads_today"] == 1


LINKEDIN_JOB = {"sections": {"job_posting": "Pivoine Analytics recrute. Python et SQL, à Paris."}}


@pytest.mark.parametrize("cards", [3])
def test_a_scan_reads_every_new_linkedin_offer_10_seconds_apart_then_triages_them(
    data_dir: Path, app: FastAPI, clock: Clock, monkeypatch: pytest.MonkeyPatch
):
    job_ids = ("4000000001", "4000000002", "4000000003")
    jobs: dict[str, object] = dict.fromkeys(job_ids, LINKEDIN_JOB)
    calls = _serve_linkedin(data_dir, monkeypatch, jobs)
    ids = _seed(data_dir, *(_linkedin_offer(job_id) for job_id in jobs))
    progress: list[tuple[int, int]] = []

    def meanwhile() -> None:  # while the scan waits, the rest of the app may write
        _write_now(data_dir)
        status = cast(Scanner, app.state.scanner).status()
        assert status.linkedin_progress is not None
        progress.append((status.linkedin_progress.read, status.linkedin_progress.total))

    clock.on_sleep = meanwhile

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        status = client.get("/api/scan").json()

    assert _calls(calls) == list(jobs)  # oldest first
    assert _reads(data_dir) == [_utc(NOON) + timedelta(seconds=10 * i) for i in range(3)]
    assert clock.slept == [10.0, 10.0]
    assert progress == [(1, 3), (2, 3)]
    assert _states(data_dir) == dict.fromkeys(ids, "triaged")
    assert status["linkedin_progress"] is None  # the scan has ended
    assert status["last_scan"]["errors"] == [
        "Outlook is not set up: set APPLAI_MS_CLIENT_ID, then run applai mail login."
    ]


@pytest.mark.parametrize("cards", [2])
def test_a_scan_triages_each_linkedin_offer_before_reading_the_next(
    data_dir: Path, app: FastAPI, clock: Clock, monkeypatch: pytest.MonkeyPatch
):
    jobs: dict[str, object] = dict.fromkeys(("4000000001", "4000000002"), LINKEDIN_JOB)
    _serve_linkedin(data_dir, monkeypatch, jobs)
    first, second = _seed(data_dir, *(_linkedin_offer(job_id) for job_id in jobs))
    during_wait: list[dict[int, str]] = []
    clock.on_sleep = lambda: during_wait.append(_states(data_dir))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()

    assert during_wait == [{first: "triaged", second: "new"}]
    assert _states(data_dir) == {first: "triaged", second: "triaged"}


@pytest.mark.parametrize(
    ("kind", "cause"),
    [
        (FailureKind.RATE_LIMIT, "limite d'usage atteinte"),
        (FailureKind.OVERLOADED, "API surchargée"),
        (FailureKind.UNKNOWN, "cause inconnue"),
    ],
)
def test_offers_that_failed_the_same_way_are_one_french_error_and_the_next_scan_triages_them(
    data_dir: Path, network: Network, clock: Clock, kind: FailureKind, cause: str
):
    page = f'<script type="application/ld+json">{json.dumps(POSTING)}</script>'
    for slug in ("first", "second", "third"):
        network.pages[f"{SITE}/{slug}"] = (200, page)
    offers = _seed(data_dir, _offer("first"), _offer("second"), _offer("third"))
    usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
    card = AgentResult(output=CARD, usage=usage)
    failed = AgentError(TRIAGE_AGENT, kind, "code 1")
    backend = FakeBackend([failed, failed, failed, card, card, card])
    watch = Watch(http=network.client, runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend", watch=watch, clock=clock)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        first_scan = client.get("/api/scan").json()["last_scan"]["errors"]
        states_between = _states(data_dir)
        specs_between = len(backend.specs)
        assert client.post("/api/scan").status_code == 202
        _scanner(client).wait()

    assert [e for e in first_scan if e.startswith("Tri ")] == [
        f"Tri impossible pour 3 offres : {cause}. Nouvel essai au prochain scan."
    ]
    assert states_between == dict.fromkeys(offers, "described")
    assert specs_between == 3  # each offer once in the scan, however it failed
    assert _states(data_dir) == dict.fromkeys(offers, "triaged")
    assert len(backend.specs) == 6  # and once more in the next scan


def test_one_offer_whose_triage_failed_is_a_french_error_in_the_singular(
    data_dir: Path, network: Network, clock: Clock
):
    page = f'<script type="application/ld+json">{json.dumps(POSTING)}</script>'
    network.pages[f"{SITE}/first"] = (200, page)
    _seed(data_dir, _offer("first"))
    backend = FakeBackend([AgentError(TRIAGE_AGENT, FailureKind.RATE_LIMIT, "code 1")])
    watch = Watch(http=network.client, runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend", watch=watch, clock=clock)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        errors = client.get("/api/scan").json()["last_scan"]["errors"]

    assert errors[-1] == (
        "Tri impossible pour 1 offre : limite d'usage atteinte. Nouvel essai au prochain scan."
    )


@pytest.mark.parametrize("cards", [2])
def test_with_50_reads_made_today_no_call_is_made_and_the_next_days_scan_reads_the_rest(
    data_dir: Path, app: FastAPI, clock: Clock, monkeypatch: pytest.MonkeyPatch
):
    jobs: dict[str, object] = dict.fromkeys(("4000000001", "4000000002"), LINKEDIN_JOB)
    calls = _serve_linkedin(data_dir, monkeypatch, jobs)
    first, second = _seed(data_dir, *(_linkedin_offer(job_id) for job_id in jobs))
    _seed(data_dir, *(
        LinkedInRead(user_id=1, offer_id=first, read_at=_utc(NOON) - timedelta(minutes=i))
        for i in range(1, 51)
    ))  # fmt: skip

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        assert _calls(calls) == []
        assert _states(data_dir) == {first: "new", second: "new"}
        clock.now = datetime(2026, 11, 21, 10, 30, tzinfo=PARIS)
        assert _scanner(client).tick() is not None
        _scanner(client).wait()

    assert _calls(calls) == list(jobs)
    assert _states(data_dir) == {first: "triaged", second: "triaged"}


def test_after_3_failed_linkedin_calls_in_a_row_the_scan_stops_reading_linkedin_and_says_why(
    data_dir: Path, app: FastAPI, monkeypatch: pytest.MonkeyPatch
):
    calls = _serve_linkedin(data_dir, monkeypatch, {})  # the server knows no job: each call fails
    ids = _seed(data_dir, *(_linkedin_offer(f"400000000{i}") for i in range(1, 5)))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        errors = client.get("/api/scan").json()["last_scan"]["errors"]

    assert _calls(calls) == ["4000000001", "4000000002", "4000000003"]
    assert errors[1:] == [
        *(f"linkedin_offer:{offer_id}:linkedin_not_read" for offer_id in ids[:3]),
        "linkedin_scan_stopped:3",
    ]
    assert _states(data_dir) == dict.fromkeys(ids, "new")


def test_without_the_linkedin_variable_the_offers_stay_new_with_one_error_naming_it(
    data_dir: Path, app: FastAPI, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv(COMMAND_VARIABLE, raising=False)
    first, second = _seed(data_dir, _linkedin_offer("4000000001"), _linkedin_offer("4000000002"))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        errors = client.get("/api/scan").json()["last_scan"]["errors"]

    assert _states(data_dir) == {first: "new", second: "new"}
    assert len(errors) == 2  # Outlook is not set up, and the variable
    assert errors[1] == "linkedin_not_set"
    assert _reads(data_dir) == []  # no call is made


def test_a_failed_linkedin_read_is_an_error_of_the_scan_and_the_other_offers_go_on(
    data_dir: Path, network: Network, app: FastAPI, monkeypatch: pytest.MonkeyPatch
):
    page = f'<script type="application/ld+json">{json.dumps(POSTING)}</script>'
    network.pages[f"{SITE}/data-engineer"] = (200, page)
    _serve_linkedin(data_dir, monkeypatch, {})  # the server knows no job
    linkedin, public = _seed(data_dir, _linkedin_offer("4000000001"), _offer("data-engineer"))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        errors = client.get("/api/scan").json()["last_scan"]["errors"]

    assert _states(data_dir) == {linkedin: "new", public: "triaged"}
    assert len(errors) == 2
    assert errors[1] == f"linkedin_offer:{linkedin}:linkedin_not_read"


def test_the_status_counts_the_linkedin_reads_of_the_day_by_the_modules_count(
    data_dir: Path, app: FastAPI
):
    (offer_id,) = _seed(data_dir, _linkedin_offer("4000000001"))
    reads = [LinkedInRead(user_id=1, offer_id=offer_id, read_at=_utc(at)) for at in (
        NOON - timedelta(days=1), NOON - timedelta(hours=3), NOON - timedelta(hours=1),
    )]  # fmt: skip
    _seed(data_dir, *reads)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        status = client.get("/api/scan").json()

    assert (status["linkedin_reads_today"], status["linkedin_reads_per_day"]) == (
        2,
        MAX_READS_PER_DAY,
    )


def test_without_a_watch_the_app_does_not_scan(tmp_path: Path):
    app = create_app(tmp_path, frontend_dir=tmp_path / "none")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/api/scan").status_code == 503
        assert client.post("/api/scan/stop").status_code == 503
        assert client.get("/api/scan").status_code == 503


def test_stop_scan_stops_a_running_scan_and_reports_active_services(
    data_dir: Path, network: Network, app: FastAPI
):
    page = f'<script type="application/ld+json">{json.dumps(POSTING)}</script>'
    network.pages[f"{SITE}/first"] = (200, page)
    network.pages[f"{SITE}/second"] = (200, page)
    network.held.add(f"{SITE}/first")
    first_offer = _offer("first")
    first_offer.source = "alert_hellowork"
    second_offer = _offer("second")
    second_offer.source = "alert_lesjeudis"
    first_id, second_id = _seed(data_dir, first_offer, second_offer)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert network.reached.wait(10)
        while_running = client.get("/api/scan").json()
        stopped = client.post("/api/scan/stop")
        stopped_again = client.post("/api/scan/stop")
        while_stopping = client.get("/api/scan").json()
        network.release.set()
        _scanner(client).wait()
        after = client.get("/api/scan").json()

    assert while_running["running"] is True
    assert while_running["stopping"] is False
    assert while_running["active_service"] == "alert_hellowork"
    assert while_running["services_used"] == ["mailbox", "alert_hellowork"]
    assert (stopped.status_code, stopped_again.status_code) == (204, 204)
    assert while_stopping["stopping"] is True
    assert after["running"] is False
    assert after["stopping"] is False
    assert after["active_service"] is None
    assert after["services_used"] == []
    assert after["last_scan"]["finished_at"] is not None
    # The first offer, read before the stop, is triaged at once; the second was never read.
    assert _states(data_dir) == {first_id: "triaged", second_id: "new"}


def test_stop_scan_when_no_scan_runs_returns_409(data_dir: Path, app: FastAPI):
    _seed(data_dir, _scan(datetime(2026, 11, 20, 10, 31, tzinfo=PARIS)))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        refused = client.post("/api/scan/stop")
        status = client.get("/api/scan").json()

    assert refused.status_code == 409
    assert status["running"] is False and status["stopping"] is False


# The old workflow's Notion database, read at the start of each scan.
NORTHWIND_ROW = notion_row(
    "https://jobs.example.org/northwind/analyste", "Analyste", "NORTHWIND", "Candidature envoyée"
)


@pytest.fixture
def notion() -> Iterator[FakeNotion]:
    server = FakeNotion()
    server.rows = [NORTHWIND_ROW]
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield server
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture
def notion_setup(data_dir: Path, notion: FakeNotion, monkeypatch: pytest.MonkeyPatch) -> FakeNotion:
    (data_dir / "notion.yaml").write_text(NOTION_YAML)
    monkeypatch.setenv("APPLAI_NOTION_TOKEN", "fictional-token")
    monkeypatch.setattr("applai.watch.notion.NOTION_API", notion.url)
    return notion


def _seed_northwind(data_dir: Path, network: Network) -> int:
    page = f'<script type="application/ld+json">{json.dumps(POSTING)}</script>'
    network.pages[f"{SITE}/northwind"] = (200, page)
    offer = _offer("northwind")
    offer.company = "Northwind"
    return _seed(data_dir, offer)[0]


def _queries(notion: FakeNotion) -> list[str]:
    """The first request of each read of the database; Notion answers one row per page."""
    return [path for path, _, body in notion.requests if "start_cursor" not in body]


def _old_workflow(data_dir: Path) -> list[Offer]:
    engine = open_database(data_dir)
    with Session(engine) as session:
        offers = list(session.scalars(select(Offer).where(Offer.origin == "old_workflow")))
    engine.dispose()
    return offers


def _notion_row(client: TestClient) -> dict[str, object]:
    services = client.get("/api/services").json()
    return next(row for row in services["applai"] if row["id"] == "notion")


def test_each_scan_reads_notion_once_before_triage(
    data_dir: Path, network: Network, app: FastAPI, backend: FakeBackend, notion_setup: FakeNotion
):
    _seed_northwind(data_dir, network)
    triaged_at_query: list[int] = []
    notion_setup.on_query = lambda: triaged_at_query.append(len(backend.specs))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()

    assert len(_queries(notion_setup)) == 1
    assert triaged_at_query == [0]  # the only query came before the only triage
    assert len(backend.specs) == 1
    assert len(_old_workflow(data_dir)) == 1


@pytest.mark.parametrize("missing", ["token", "notion.yaml"])
def test_without_the_token_or_notion_yaml_the_scan_goes_on_and_records_nothing(
    data_dir: Path,
    network: Network,
    app: FastAPI,
    notion_setup: FakeNotion,
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
):
    offer_id = _seed_northwind(data_dir, network)
    if missing == "token":
        monkeypatch.delenv("APPLAI_NOTION_TOKEN")
    else:
        (data_dir / "notion.yaml").unlink()

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        row = _notion_row(client)

    assert notion_setup.requests == []
    assert _old_workflow(data_dir) == []
    assert _states(data_dir) == {offer_id: "triaged"}
    assert row["last_error"] is None


def test_an_offer_of_northwind_shows_the_old_workflows_row_of_northwind_on_review(
    data_dir: Path, network: Network, app: FastAPI, notion_setup: FakeNotion
):
    offer_id = _seed_northwind(data_dir, network)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        [card] = client.get("/api/review", params={"view": "to_review"}).json()

    assert card["id"] == offer_id
    assert card["earlier_application"] == {
        "company": "NORTHWIND",
        "title": "Analyste",
        "status": "Candidature envoyée",
        "count": 1,
    }


def test_the_offers_the_sync_creates_for_applied_rows_are_never_triaged_nor_listed_on_review(
    data_dir: Path, network: Network, app: FastAPI, backend: FakeBackend, notion_setup: FakeNotion
):
    offer_id = _seed_northwind(data_dir, network)
    notion_setup.rows.append(notion_row(f"{SITE}/other", "Ingénieur", "Autre", "Refus"))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        cards = {
            view: [card["id"] for card in client.get("/api/review", params={"view": view}).json()]
            for view in ("to_review", "later", "screened_out")
        }

    synced = _old_workflow(data_dir)
    assert len(synced) == 2
    assert {offer.state for offer in synced} == {"new"}
    assert len(backend.specs) == 1  # the seeded offer's triage only
    assert cards == {"to_review": [offer_id], "later": [], "screened_out": []}


TODO_PAGE = f'<script type="application/ld+json">{json.dumps(POSTING)}</script>'


def _todo(slug: str, status: str | None = "A postuler ASAP") -> Offer:
    """A row of the old workflow's Notion database, as the sync keeps it."""
    return Offer(user_id=1, url=f"{SITE}/{slug}", title="Ingénieur IA (H/F)",
                 company="Exemple Industries", origin="old_workflow",
                 notion_status=status)  # fmt: skip


def test_a_to_do_old_workflow_offer_is_described_and_triaged_by_one_scan_and_listed_for_review(
    data_dir: Path, network: Network, app: FastAPI, backend: FakeBackend
):
    network.pages[f"{SITE}/ingenieur-ia"] = (200, TODO_PAGE)
    (offer_id,) = _seed(data_dir, _todo("ingenieur-ia"))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        cards = client.get("/api/review", params={"view": "to_review"}).json()

    [offer] = _old_workflow(data_dir)
    assert (offer.id, offer.state, offer.origin) == (offer_id, "triaged", "old_workflow")
    assert "bibliothèques" in (offer.description or "")
    assert [card["id"] for card in cards] == [offer_id]
    assert len(backend.specs) == 1


@pytest.mark.parametrize("status", ["Candidature envoyée", "Refus", None])
def test_an_old_workflow_offer_that_is_sent_refused_or_without_status_is_neither_read_nor_triaged(
    data_dir: Path, network: Network, app: FastAPI, backend: FakeBackend, status: str | None
):
    network.pages[f"{SITE}/ingenieur-ia"] = (200, TODO_PAGE)
    (offer_id,) = _seed(data_dir, _todo("ingenieur-ia", status))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()

    assert _states(data_dir) == {offer_id: "new"}
    assert backend.specs == []
    assert [o.description for o in _old_workflow(data_dir)] == [None]


def test_a_page_that_fails_leaves_the_to_do_offer_new_and_the_next_scan_reads_it_again(
    data_dir: Path, network: Network, app: FastAPI, backend: FakeBackend, clock: Clock
):
    network.pages[f"{SITE}/ingenieur-ia"] = (503, "down")
    (offer_id,) = _seed(data_dir, _todo("ingenieur-ia"))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        [failed] = _old_workflow(data_dir)
        first_errors = client.get("/api/scan").json()["last_scan"]["errors"]

        network.pages[f"{SITE}/ingenieur-ia"] = (200, TODO_PAGE)
        clock.now += timedelta(hours=1)
        assert client.post("/api/scan").status_code == 202
        _scanner(client).wait()

    assert (failed.state, failed.detail_error) == ("new", "the page answered HTTP 503")
    assert failed.description is None
    assert any(f"Offer {offer_id}" in error for error in first_errors)
    [read] = _old_workflow(data_dir)
    assert (read.id, read.state, read.detail_error) == (offer_id, "triaged", None)
    assert len(backend.specs) == 1


def test_a_notion_failure_writes_nothing_shows_in_french_and_the_next_scan_tries_again(
    data_dir: Path, network: Network, app: FastAPI, notion_setup: FakeNotion
):
    offer_id = _seed_northwind(data_dir, network)
    notion_setup.answer = (503, {"object": "error", "message": "upstream-secret"})

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        failed = _notion_row(client)
        assert _old_workflow(data_dir) == []
        assert _states(data_dir) == {offer_id: "triaged"}  # the scan went on

        notion_setup.answer = None
        assert client.post("/api/scan").status_code == 202  # the scan had errors: no cooldown
        _scanner(client).wait()
        retried = _notion_row(client)

    assert failed["state"] == "red"
    assert failed["last_error"] == "Notion n'a pas pu être lu. Nouvel essai au prochain scan."
    assert "upstream-secret" not in str(failed)
    assert len(_queries(notion_setup)) == 2  # one per scan
    assert len(_old_workflow(data_dir)) == 1
    assert retried["state"] == "green"  # read again: the failure is over
    assert retried["last_error"] is None
    assert retried["last_error_at"] == failed["last_error_at"]  # and still shown


@pytest.mark.parametrize("read_fails", [False, True])
def test_a_scan_reading_notion_never_hides_nor_replaces_a_failed_write(
    data_dir: Path, network: Network, app: FastAPI, notion_setup: FakeNotion, read_fails: bool
):
    from applai.watch.notion import set_write_status

    _seed_northwind(data_dir, network)
    write_error = "Notion write failed: upstream"
    set_write_status(data_dir, ok=False, error=write_error)
    if read_fails:
        notion_setup.answer = (503, {"object": "error", "message": "upstream-secret"})

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
        row = _notion_row(client)

    assert row["state"] == ("red" if read_fails else "green")  # a read after the failed write
    assert row["last_error"] == write_error
