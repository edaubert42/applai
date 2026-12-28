"""What the scan tests share: a fake clock and network, a Triage card and the app on them."""

import threading
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import Application, LinkedInRead, LinkedInSearch, LinkedInStop, Offer, Scan
from applai.offers.triage import TRIAGE_MODEL
from applai.watch.scan import Watch

PARIS = ZoneInfo("Europe/Paris")
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=PARIS)
SITE = "https://jobs.example.org/pivoine-analytics"


CARD = {
    "score": 78,
    "tags": {tag: {"text": "Non précisé", "verdict": "?"}
             for tag in ("location", "work_mode", "contract", "experience", "salary")},
    "about": "Pivoine Analytics aide les bibliothèques.",
    "mission": ["Construire les pipelines de données", "Écrire du Python et du SQL"],
    "pros": [{"text": "Data engineering", "topic": "job"}],
    "cons": [],
    "fixed_term_months": None, "work_mode": None, "years_required": None, "contract": "cdi",
    "seniority": None, "hands_on": None, "sells": None, "trains": None, "ai_core": None,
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


def seed_rows(
    data_dir: Path, *rows: Scan | Offer | LinkedInRead | LinkedInSearch | LinkedInStop | Application
) -> list[int]:
    engine = open_database(data_dir)
    with Session(engine) as session:
        session.add_all(rows)
        session.commit()
        ids = [row.id for row in rows]
    engine.dispose()
    return ids


def scanner_of(client: TestClient) -> Any:  # applai.pipeline.scanner.Scanner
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
