"""A by-hand application (« À la main »): the candidate adds an offer by its URL to apply to it
themselves; its page is read at once, it is accepted, and no agent of the pipeline runs on it.
The real app on a real database; the network and the models are mocked."""

import json
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.apply.by_hand import BY_HAND, UNREADABLE
from applai.control.supervisor import tick
from applai.database import open_database
from applai.models import AgentRun, Application, Offer, Scan, StateChange, Supervision
from applai.texts.capture import JOBTEASER_WAITING
from applai.texts.form_reader import to_read
from applai.watch.scan import Watch

EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
URL = "https://jobs.example.org/pivoine-analytics/data-engineer"
JOBTEASER = "https://ecole-des-tilleuls.jobteaser.com/fr/job-offers/4521-data-engineer"
POSTING = {
    "@type": "JobPosting", "title": "Data engineer H/F",
    "description": "<p>Pivoine Analytics aide les bibliothèques à prêter mieux.</p>",
    "hiringOrganization": {"@type": "Organization", "name": "Pivoine Analytics"},
}  # fmt: skip
PAGE = f'<html><script type="application/ld+json">{json.dumps(POSTING)}</script></html>'
SIGN_IN = "<main><h1>Se connecter</h1><form><input type='password'><button>OK</button></form>"
PASTED = {"title": "Stage - Data engineer (H/F)", "company": "Pivoine Analytics",
          "text": "You will build the data pipelines of our libraries, with your team"}  # fmt: skip

type Serve = Callable[[httpx2.Request], httpx2.Response]


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    engine = open_database(tmp_path)
    with Session(engine) as session, session.begin():  # today's scan is done: none at startup
        now = datetime.now(UTC).replace(tzinfo=None)
        session.add(Scan(user_id=1, by_hand=False, started_at=now, finished_at=now, errors=[]))
    yield engine
    engine.dispose()


def _pages(pages: dict[str, str]) -> Serve:
    """The network: the HTML each URL answers, any other a 404."""

    def serve(request: httpx2.Request) -> httpx2.Response:
        html = pages.get(str(request.url))
        return httpx2.Response(404) if html is None else httpx2.Response(200, text=html)

    return serve


def _client(tmp_path: Path, backend: FakeBackend, serve: Serve) -> TestClient:
    http = httpx2.Client(transport=httpx2.MockTransport(serve))
    watch = Watch(http=http, runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(tmp_path, frontend_dir=tmp_path / "none", watch=watch, clock=lambda: NOON)
    app.state.address = "http://127.0.0.1:8000"  # as applai serve sets it: the form_reader may run
    return TestClient(app, base_url="http://127.0.0.1")


def _by_hand(client: TestClient, url: str = URL, **pasted: str) -> Any:
    return client.post("/api/by-hand", json={"url": url, **pasted})


def _count(engine: Engine, model: type[Any]) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


def _offer(engine: Engine, url: str, state: str) -> Offer:
    """The fictional Pivoine Analytics' offer at url, described."""
    with Session(engine, expire_on_commit=False) as session, session.begin():
        offer = Offer(user_id=1, url=url, title="Data engineer", company="Pivoine Analytics",
                      description="Pivoine Analytics aide les bibliothèques.",
                      state=state)  # fmt: skip
        session.add(offer)
        return offer


def _application(engine: Engine) -> Application:
    with Session(engine) as session:
        return session.scalars(select(Application)).one()


def test_a_readable_url_stores_a_described_accepted_offer_and_one_by_hand_application(
    tmp_path: Path, engine: Engine
):
    backend = FakeBackend([])

    with _client(tmp_path, backend, _pages({URL: PAGE})) as client:
        added = _by_hand(client)

    assert added.status_code == 201
    application = _application(engine)
    with Session(engine) as session:
        offer = session.scalars(select(Offer)).one()
        moves = session.execute(
            select(StateChange.from_state, StateChange.to_state, StateChange.actor)
            .where(StateChange.application_id.is_(None))
            .order_by(StateChange.id)
        ).all()
    assert added.json() == {
        "application_id": application.id, "title": "Data engineer H/F",
        "company": "Pivoine Analytics", "language": "fr", "cv_title": "Data engineer",
    }  # fmt: skip
    assert (offer.origin, offer.state) == ("manual", "accepted")
    assert "bibliothèques" in (offer.description or "")
    assert [tuple(m) for m in moves] == [("new", "described", "watch"),
                                         ("described", "accepted", "candidate")]  # fmt: skip
    assert (application.state, application.by_hand_at) == ("created", NOON.replace(tzinfo=None))
    assert (application.form_url, application.form_url_error) == (None, None)  # find_form never ran
    assert backend.specs == [] and _count(engine, AgentRun) == 0  # nor the form_reader


@pytest.mark.parametrize(
    ("url", "pages"),
    [(URL, {}), (JOBTEASER, {JOBTEASER: PAGE}), (URL, {URL: SIGN_IN})],
    ids=["http_error", "extension_host", "sign_in_page"],
)
def test_a_page_that_cannot_be_read_asks_for_its_text_then_the_text_adds_it_once(
    tmp_path: Path, engine: Engine, url: str, pages: dict[str, str]
):
    backend = FakeBackend([])

    with _client(tmp_path, backend, _pages(pages)) as client:
        refused = _by_hand(client, url)
        empty = _count(engine, Application), _count(engine, Offer)
        added = _by_hand(client, url, **PASTED)
        again = _by_hand(client, url, **PASTED)

    assert (refused.status_code, refused.json()["detail"]) == (422, UNREADABLE)
    assert empty == (0, 0)
    assert (added.status_code, again.status_code) == (201, 409)
    assert added.json()["language"] == "en"
    assert added.json()["cv_title"] == "Data engineer"  # the contract word is cut off
    application = _application(engine)
    with Session(engine) as session:
        offer = session.get_one(Offer, application.offer_id)
    assert (offer.title, offer.company, offer.description, offer.state) == (
        PASTED["title"], PASTED["company"], PASTED["text"], "accepted")  # fmt: skip
    assert application.by_hand_at is not None and backend.specs == []


def test_an_offer_with_an_application_answers_409_naming_it_and_one_without_becomes_by_hand(
    tmp_path: Path, engine: Engine
):
    taken, known = _offer(engine, URL, "accepted"), _offer(engine, JOBTEASER, "triaged")
    with Session(engine, expire_on_commit=False) as session, session.begin():
        drafted = Application(user_id=1, offer_id=taken.id, state="drafted")
        session.add(drafted)

    with _client(tmp_path, FakeBackend([]), _pages({})) as client:  # no page is read
        refused = _by_hand(client)
        added = _by_hand(client, JOBTEASER)

    assert (refused.status_code, refused.json()["detail"]) == (409, {"taken": {
        "offer_id": taken.id, "application_id": drafted.id, "state": "drafted",
        "title": "Data engineer", "company": "Pivoine Analytics"}})  # fmt: skip
    assert added.status_code == 201
    with Session(engine) as session:
        mine = session.scalars(select(Application).where(Application.offer_id == known.id)).one()
        assert session.get_one(Application, drafted.id).by_hand_at is None
    assert mine.by_hand_at == NOON.replace(tzinfo=None)
    assert (_count(engine, Offer), _count(engine, Application)) == (2, 2)


def test_a_by_hand_application_is_never_picked_up(tmp_path: Path, engine: Engine):
    backend = FakeBackend([])
    copilot = {"url": JOBTEASER, "html": PAGE, "tab_id": 812, "language": "fr", "photo": "auto"}

    with _client(tmp_path, backend, _pages({})) as client:
        application_id = _by_hand(client, JOBTEASER, **PASTED).json()["application_id"]
        with Session(engine) as session, session.begin():  # as if a form step had run
            application = session.get_one(Application, application_id)
            application.form_url_error = JOBTEASER_WAITING
        links = client.get("/api/browser/apply-links", headers=EXTENSION)
        refusals = [
            client.post(f"/api/applications/{application_id}/{route}")
            for route in ("draft", "fill", "review")
        ] + [
            client.put(f"/api/applications/{application_id}/form-url", json={"url": URL}),
            client.post("/api/browser/copilot", json=copilot, headers=EXTENSION),
        ]
        tick(engine, tmp_path, AgentRunner(backend), lambda: NOON)

    with Session(engine) as session, session.begin():
        application = session.get_one(Application, application_id)
        application.form_url = URL  # even with a form's URL, the form_reader never reads it
        assert not to_read(application)
        session.rollback()
    assert (links.status_code, links.json()) == (200, [])
    assert [(r.status_code, r.json()["detail"]) for r in refusals] == [(409, BY_HAND)] * 5
    assert _count(engine, Supervision) == 0 and backend.specs == []
    assert _application(engine).state == "created"


def test_a_send_outside_moves_it_to_sent_and_the_board_shows_it_by_hand(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, FakeBackend([]), _pages({URL: PAGE})) as client:
        application_id = _by_hand(client).json()["application_id"]
        sent = client.post(f"/api/applications/{application_id}/sent-outside")
        board = client.get("/api/applications").json()

    assert sent.status_code == 204
    assert _application(engine).state == "sent"
    [row] = board["sent"]
    assert (row["id"], row["by_hand_at"]) == (application_id, "2026-11-20T12:00:00Z")


def test_the_board_gives_a_by_hand_row_the_language_and_cv_title_the_add_answered(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, FakeBackend([]), _pages({URL: PAGE})) as client:
        added = _by_hand(client).json()
        board = client.get("/api/applications").json()

    [row] = board["in_progress"]
    assert (row["language"], row["cv_title"]) == (added["language"], added["cv_title"])
    assert (row["language"], row["cv_title"]) == ("fr", "Data engineer")


LONG_ROLE = "Senior Machine Learning Platform Engineer"  # 41 characters: kept
TOO_LONG_ROLE = f"{LONG_ROLE} Lead"  # 46: over the headline's 45


@pytest.mark.parametrize(
    ("title", "cv_title"),
    [
        ("CDI - AI Builder - (F/H/X)", "AI Builder"),
        ("AI Engineer - CDI Paris - Brightlake Data & AI", "AI Engineer"),
        ("AI Product Builder - AI Product Manager - H/F", "AI Product Builder"),
        ("Forward Deployed Engineer, Mid-Market - Paris 🇫🇷", "Forward Deployed Engineer"),
        ("[Northwind AI] - FDE", "FDE"),
        ("Applied AI Engineer", "Applied AI Engineer"),
        (f"{LONG_ROLE} - Paris", LONG_ROLE),
        (f"{TOO_LONG_ROLE} - Paris", None),
        ("CDI - H/F", None),
    ],
)
def test_the_cv_title_proposed_is_the_role_cut_out_of_the_offers_title(
    tmp_path: Path, engine: Engine, title: str, cv_title: str | None
):
    pasted = {**PASTED, "title": title, "company": "Brightlake"}

    with _client(tmp_path, FakeBackend([]), _pages({})) as client:
        added = _by_hand(client, **pasted)
        board = client.get("/api/applications").json()

    assert (added.status_code, added.json()["cv_title"]) == (201, cv_title)
    [row] = board["in_progress"]
    assert row["cv_title"] == cv_title  # applications.py gives the same defaults


def test_two_calls_at_once_with_the_same_url_leave_one_offer_and_one_application(
    tmp_path: Path, engine: Engine
):
    both_read = threading.Barrier(2, timeout=10)
    pages = _pages({URL: PAGE})

    def serve(request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == URL:  # neither writes before both have read the page
            both_read.wait()
        return pages(request)

    with _client(tmp_path, FakeBackend([]), serve) as client, ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(_by_hand, client) for _ in range(2)]
        answers = sorted(call.result(30).status_code for call in calls)
        both_read.reset()
        retried = _by_hand(client)

    assert answers == [201, 409]
    assert retried.status_code == 409
    assert (_count(engine, Offer), _count(engine, Application)) == (1, 1)
    assert _application(engine).by_hand_at is not None


WATCH_LINKEDIN = "https://www.linkedin.com/comm/jobs/view/4100000001/"
PASTED_LINKEDIN = "https://www.linkedin.com/jobs/view/4100000001/"


def test_a_linkedin_offer_known_in_its_other_form_becomes_by_hand_without_a_second_offer(
    tmp_path: Path, engine: Engine
):
    known = _offer(engine, WATCH_LINKEDIN, "triaged")

    with _client(tmp_path, FakeBackend([]), _pages({})) as client:
        added = _by_hand(client, PASTED_LINKEDIN, **PASTED)
        again = _by_hand(client, PASTED_LINKEDIN, **PASTED)

    assert (added.status_code, again.status_code) == (201, 409)
    assert again.json()["detail"]["taken"]["offer_id"] == known.id
    assert _application(engine).offer_id == known.id
    assert (_count(engine, Offer), _count(engine, Application)) == (1, 1)


def test_two_forms_of_a_url_added_by_hand_at_once_leave_one_offer_and_one_application(
    tmp_path: Path, engine: Engine
):
    both_read = threading.Barrier(2, timeout=10)
    pages = _pages({URL: PAGE})

    def serve(request: httpx2.Request) -> httpx2.Response:
        both_read.wait()  # neither writes before both have read the page
        return pages(request)

    other_case = URL.replace("jobs.example.org", "Jobs.Example.org")
    with _client(tmp_path, FakeBackend([]), serve) as client, ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(_by_hand, client, url) for url in (URL, other_case)]
        answers = sorted(call.result(30).status_code for call in calls)

    assert answers == [201, 409]
    assert (_count(engine, Offer), _count(engine, Application)) == (1, 1)
