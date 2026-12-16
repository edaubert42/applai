"""JobTeaser's pages, read by the applAI extension in the candidate's Chrome: the real app."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import Offer, Scan
from applai.offers.triage import TRIAGE_MODEL
from applai.watch.scan import Watch

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=ZoneInfo("Europe/Paris"))
EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
JOBTEASER = "https://ecole-des-tilleuls.jobteaser.com/fr/job-offers/4521-data-engineer"
WTTJ = "https://www.welcometothejungle.com/fr/companies/givre-energie/jobs/data-engineer_paris"
WORKDAY = "https://givre-energie.wd3.myworkdayjobs.com/fr-FR/Careers/job/Paris/Data-Engineer_JR100"
WORKABLE = "https://apply.workable.com/givre-energie/j/A1B2C3D4E5"
SITE = "https://jobs.example.org/pivoine-analytics/data-engineer"
POSTING = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "description": "<p>Givre Énergie mesure ses réseaux de chaleur. Python et SQL.</p>",
    "hiringOrganization": {"@type": "Organization", "name": "Givre Énergie"},
    "jobLocation": {"@type": "Place", "address": {"addressLocality": "Paris"}},
    "employmentType": "FULL_TIME",
    "baseSalary": {"currency": "EUR", "value": {"minValue": 45000, "maxValue": 52000}},
}
PAGE = f'<script type="application/ld+json">{json.dumps(POSTING)}</script>'
CARD = {
    "score": 78,
    "tags": {tag: {"text": "Non précisé", "verdict": "?"}
             for tag in ("location", "work_mode", "contract", "experience", "salary")},
    "about": "Givre Énergie mesure ses réseaux de chaleur.",
    "mission": ["Construire les pipelines de données", "Écrire du Python et du SQL"],
    "pros": [{"text": "Data engineering", "topic": "job"}],
    "cons": [],
    "fixed_term_months": None, "work_mode": None, "years_required": None, "contract": "cdi",
    "seniority": None, "hands_on": None, "sells": None, "trains": None,
}  # fmt: skip


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    write_profile_without_cv_sources(tmp_path)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    monkeypatch.delenv("APPLAI_MS_CLIENT_ID", raising=False)
    return tmp_path


@pytest.fixture
def asked() -> list[str]:
    """The URLs applAI asks the network for; every one answers PAGE."""
    return []


@pytest.fixture
def now() -> list[datetime]:
    """The time the app sees, now[0], moved by a test."""
    return [NOON]


@pytest.fixture
def app(data_dir: Path, asked: list[str], now: list[datetime]) -> FastAPI:
    def serve(request: httpx2.Request) -> httpx2.Response:
        asked.append(str(request.url))
        return httpx2.Response(200, text=PAGE, headers={"Content-Type": "text/html"})

    usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
    runner = AgentRunner(FakeBackend([AgentResult(output=CARD, usage=usage)]))
    http = httpx2.Client(transport=httpx2.MockTransport(serve))
    watch = Watch(http=http, runner=runner, ms_client_id=None)
    return create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: now[0])


def _seed(
    data_dir: Path,
    *urls: str,
    state: str = "new",
    scanned: bool = True,
    title: str = "Data engineer",
    notion_status: str | None = None,
) -> list[int]:
    """Offers at urls; scanned: today's 08:30 scan is done, so none runs at startup;
    notion_status: the offers are the old workflow's rows."""
    origin = "old_workflow" if notion_status else "applai"
    engine = open_database(data_dir)
    with Session(engine) as session:
        offers = [Offer(user_id=1, url=url, title=title, company="Givre Énergie", state=state,
                        origin=origin, notion_status=notion_status) for url in urls]  # fmt: skip
        session.add_all(offers)
        if scanned:
            done = datetime(2026, 11, 20, 7, 31)  # 08:31 in Paris, as UTC
            session.add(Scan(user_id=1, by_hand=False, started_at=done, finished_at=done,
                             new_offers=0, errors=[]))  # fmt: skip
        session.commit()
        ids = [offer.id for offer in offers]
    engine.dispose()
    return ids


def _scan(data_dir: Path, started: datetime, finished: datetime | None) -> None:
    """A scan of the watch that ran from started to finished (UTC), none while it runs."""
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        session.add(Scan(user_id=1, by_hand=True, started_at=started, finished_at=finished,
                         new_offers=0, errors=[]))  # fmt: skip
    engine.dispose()


def _offers(data_dir: Path) -> dict[int, Offer]:
    engine = open_database(data_dir)
    with Session(engine) as session:
        offers = {offer.id: offer for offer in session.scalars(select(Offer))}
    engine.dispose()
    return offers


def test_a_scan_leaves_a_jobteaser_offer_new_unread_and_lists_it_for_the_extension(
    data_dir: Path, asked: list[str], app: FastAPI
):
    jobteaser, other = _seed(data_dir, JOBTEASER, SITE, scanned=False)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        app.state.scanner.wait()
        pages = client.get("/api/browser/pages", headers=EXTENSION)

    assert JOBTEASER not in asked
    assert SITE in asked
    states = {id_: offer.state for id_, offer in _offers(data_dir).items()}
    assert states == {jobteaser: "new", other: "triaged"}
    assert pages.json() == [{"offer_id": jobteaser, "url": JOBTEASER}]


TO_DO = "A postuler ASAP"


def test_a_to_do_old_workflow_offer_of_an_extension_site_is_listed_read_and_triaged(
    data_dir: Path, app: FastAPI
):
    (offer_id,) = _seed(data_dir, WTTJ, notion_status=TO_DO)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        listed = client.get("/api/browser/pages", headers=EXTENSION).json()
        sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": PAGE}, headers=EXTENSION)
        after = client.get("/api/browser/pages", headers=EXTENSION).json()

    assert listed == [{"offer_id": offer_id, "url": WTTJ}]
    assert sent.status_code == 204
    offer = _offers(data_dir)[offer_id]
    assert (offer.origin, offer.state) == ("old_workflow", "triaged")
    assert "réseaux de chaleur" in (offer.description or "")
    assert after == []


@pytest.mark.parametrize("status", ["Candidature envoyée", "Refus"])
def test_an_old_workflow_offer_sent_or_refused_in_notion_is_not_listed_for_the_extension(
    data_dir: Path, app: FastAPI, status: str
):
    (offer_id,) = _seed(data_dir, WTTJ, notion_status=status)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        listed = client.get("/api/browser/pages", headers=EXTENSION).json()

    assert listed == []
    assert _offers(data_dir)[offer_id].state == "new"


def test_a_to_do_old_workflow_offer_whose_page_keeps_failing_stays_new_and_is_read_again(
    data_dir: Path, app: FastAPI, now: list[datetime]
):
    (offer_id,) = _seed(data_dir, WTTJ, notion_status=TO_DO)
    failure = f"/api/browser/pages/{offer_id}/failure"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        for hour in (0, 1):  # the alert would describe an applAI offer after the second
            now[0] = NOON + timedelta(hours=hour)
            assert client.post(failure, json={"status": 403}, headers=EXTENSION).status_code == 204
            failed_at = now[0].astimezone(UTC).replace(tzinfo=None)
            _scan(data_dir, failed_at + timedelta(seconds=1), failed_at + timedelta(minutes=2))
        failed = _offers(data_dir)[offer_id]
        listed = client.get("/api/browser/pages", headers=EXTENSION).json()
        sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": PAGE}, headers=EXTENSION)

    assert (failed.state, failed.description) == ("new", None)
    assert failed.detail_error == "the page answered HTTP 403"
    assert listed == [{"offer_id": offer_id, "url": WTTJ}]
    assert sent.status_code == 204
    read = _offers(data_dir)[offer_id]
    assert (read.state, read.detail_error) == ("triaged", None)
    assert len(_offers(data_dir)) == 1


# Workday refuses applAI's requests (HTTP 429), Workable draws its pages by script: Chrome reads.
@pytest.mark.parametrize("url", [WTTJ, WORKDAY, WORKABLE])
def test_a_scan_leaves_an_extension_site_offer_new_unread_without_error(
    data_dir: Path, asked: list[str], app: FastAPI, url: str
):
    offer_id, other = _seed(data_dir, url, SITE, scanned=False)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        app.state.scanner.wait()
        pages = client.get("/api/browser/pages", headers=EXTENSION)
        errors = client.get("/api/scan").json()["last_scan"]["errors"]

    assert url not in asked
    assert SITE in asked
    assert not any(error.startswith("Offer ") for error in errors)
    states = {id_: offer.state for id_, offer in _offers(data_dir).items()}
    assert states == {offer_id: "new", other: "triaged"}
    assert _offers(data_dir)[offer_id].detail_error is None
    assert pages.json() == [{"offer_id": offer_id, "url": url}]


def test_a_page_sent_for_a_welcome_to_the_jungle_offer_describes_it(
    data_dir: Path, asked: list[str], app: FastAPI
):
    (offer_id,) = _seed(data_dir, WTTJ)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": PAGE}, headers=EXTENSION)

    assert sent.status_code == 204
    assert WTTJ not in asked
    offer = _offers(data_dir)[offer_id]
    assert offer.description == "Givre Énergie mesure ses réseaux de chaleur. Python et SQL."
    assert offer.state == "triaged"  # described, then triaged in the background


def test_a_welcome_to_the_jungle_offer_whose_page_was_refused_over_http_is_listed(
    data_dir: Path, app: FastAPI
):
    (offer_id,) = _seed(data_dir, WTTJ)
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        session.get_one(Offer, offer_id).detail_error = "the page answered HTTP 403"
    engine.dispose()

    with TestClient(app, base_url="http://127.0.0.1") as client:
        listed = client.get("/api/browser/pages", headers=EXTENSION)

    assert listed.json() == [{"offer_id": offer_id, "url": WTTJ}]


def test_a_page_sent_by_the_extension_describes_the_offer_then_triages_it(
    data_dir: Path, asked: list[str], app: FastAPI
):
    (offer_id,) = _seed(data_dir, JOBTEASER)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": PAGE}, headers=EXTENSION)

    assert sent.status_code == 204
    assert JOBTEASER not in asked
    offer = _offers(data_dir)[offer_id]
    assert offer.description == "Givre Énergie mesure ses réseaux de chaleur. Python et SQL."
    assert (offer.location, offer.contract) == ("Paris", "FULL_TIME")
    assert offer.salary == "45000-52000 EUR"
    assert offer.state == "triaged"  # described, then triaged in the background


def test_both_routes_accept_chrome_which_sends_no_origin_on_a_get(data_dir: Path, app: FastAPI):
    (offer_id,) = _seed(data_dir, JOBTEASER)
    chrome = {"Sec-Fetch-Site": "none"}  # what the extension's fetch really sends: no Origin

    with TestClient(app, base_url="http://127.0.0.1") as client:
        listed = client.get("/api/browser/pages", headers=chrome)
        sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": PAGE}, headers=chrome)

    assert listed.status_code == 200
    assert [page["offer_id"] for page in listed.json()] == [offer_id]
    assert sent.status_code == 204
    assert _offers(data_dir)[offer_id].state != "new"


@pytest.mark.parametrize(
    "headers",
    [{"Origin": "https://evil.example"}, {"Origin": "chrome-extension://" + "a" * 32},
     {"Origin": "http://127.0.0.1"}],
    ids=["another-site", "another-extension", "the-app-itself"],
)  # fmt: skip
def test_both_routes_refuse_another_origin(data_dir: Path, app: FastAPI, headers: dict[str, str]):
    (offer_id,) = _seed(data_dir, JOBTEASER)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        listed = client.get("/api/browser/pages", headers=headers)
        sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": PAGE}, headers=headers)

    assert (listed.status_code, sent.status_code) == (403, 403)
    assert _offers(data_dir)[offer_id].state == "new"


@pytest.mark.parametrize(("url", "state"), [(JOBTEASER, "described"), (SITE, "new")])
def test_a_page_for_an_offer_that_is_not_waiting_is_refused(
    data_dir: Path, app: FastAPI, url: str, state: str
):
    (offer_id,) = _seed(data_dir, url, state=state)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": PAGE}, headers=EXTENSION)
        missing = client.post("/api/browser/pages/999", json={"html": PAGE}, headers=EXTENSION)

    assert (sent.status_code, missing.status_code) == (409, 404)
    assert _offers(data_dir)[offer_id].state == state


def test_an_offer_screening_sets_aside_is_neither_listed_nor_read(data_dir: Path, app: FastAPI):
    (offer_id,) = _seed(data_dir, JOBTEASER, title="Senior data engineer")  # an excluded word

    with TestClient(app, base_url="http://127.0.0.1") as client:
        listed = client.get("/api/browser/pages", headers=EXTENSION).json()
        sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": PAGE}, headers=EXTENSION)

    assert (listed, sent.status_code) == ([], 409)
    offer = _offers(data_dir)[offer_id]
    assert (offer.state, offer.description) == ("screened_out", None)


def test_without_the_profile_no_page_is_listed_nor_read(data_dir: Path, app: FastAPI):
    (offer_id,) = _seed(data_dir, JOBTEASER)
    (data_dir / "profile.yaml").unlink()  # nothing can be screened

    with TestClient(app, base_url="http://127.0.0.1") as client:
        listed = client.get("/api/browser/pages", headers=EXTENSION).json()
        sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": PAGE}, headers=EXTENSION)

    assert (listed, sent.status_code) == ([], 409)
    assert _offers(data_dir)[offer_id].state == "new"


def test_the_extension_is_connected_within_5_minutes_of_its_last_ask(
    data_dir: Path, app: FastAPI, now: list[datetime]
):
    _seed(data_dir)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        before = client.get("/api/browser/status").json()
        client.get("/api/browser/pages", headers=EXTENSION)
        now[0] = NOON + timedelta(minutes=5)
        within = client.get("/api/browser/status").json()
        now[0] = NOON + timedelta(minutes=5, seconds=1)
        after = client.get("/api/browser/status").json()

    assert before == {"connected": False, "last_asked_at": None}
    assert within == {"connected": True, "last_asked_at": "2026-11-20T11:00:00Z"}
    assert after["connected"] is False
    assert datetime.fromisoformat(after["last_asked_at"]) == NOON.astimezone(UTC)


def test_a_failed_page_waits_for_the_next_scan_and_a_second_failure_triages_the_alert(
    data_dir: Path, app: FastAPI, now: list[datetime]
):
    (offer_id,) = _seed(data_dir, JOBTEASER)
    failure = f"/api/browser/pages/{offer_id}/failure"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        first = client.post(failure, json={"status": 403}, headers=EXTENSION)
        before_scan = client.get("/api/browser/pages", headers=EXTENSION).json()
        now[0] = NOON + timedelta(minutes=1)
        assert client.post("/api/scan").status_code == 202
        app.state.scanner.wait()
        after_scan = client.get("/api/browser/pages", headers=EXTENSION).json()
        second = client.post(failure, json={"status": 403}, headers=EXTENSION)
        review = client.get("/api/review", params={"view": "to_review"}).json()

    assert (first.status_code, second.status_code) == (204, 204)
    assert before_scan == []
    assert after_scan == [{"offer_id": offer_id, "url": JOBTEASER}]
    offer = _offers(data_dir)[offer_id]
    assert offer.state == "triaged"  # from the alert's fields
    assert offer.detail_error == "the page answered HTTP 403"
    assert offer.description is not None and "Data engineer" in offer.description
    assert [(card["id"], card["full_text_read"]) for card in review] == [(offer_id, False)]


def test_a_scan_does_not_triage_again_an_offer_whose_posted_page_is_triaging(data_dir: Path):
    (offer_id,) = _seed(data_dir, JOBTEASER)
    usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
    hold = threading.Event()
    backend = FakeBackend([AgentResult(output=CARD, usage=usage)] * 2, hold=hold)
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
    later = NOON + timedelta(minutes=1)  # the 08:30 scan is old enough for one by hand
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: later)
    page = f"/api/browser/pages/{offer_id}"

    with TestClient(app, base_url="http://127.0.0.1") as client, ThreadPoolExecutor() as pool:
        sent = pool.submit(client.post, page, json={"html": PAGE}, headers=EXTENSION)
        try:
            assert backend.started.wait(10)  # the page's Triage runs, held in the runner
            assert client.post("/api/scan").status_code == 202
            app.state.scanner.wait(10)
            calls_while_held = len(backend.specs)
            status = client.get("/api/scan").json()
        finally:
            hold.set()
        assert sent.result(10).status_code == 204

    assert calls_while_held == 1
    last = status["last_scan"]
    assert last["finished_at"] is not None
    assert not any(f"Offer {offer_id}" in error for error in last["errors"])
    assert _offers(data_dir)[offer_id].state == "triaged"


def test_a_page_that_fails_during_a_scan_waits_for_the_next_scan_to_start(
    data_dir: Path, app: FastAPI
):
    (offer_id,) = _seed(data_dir, JOBTEASER)
    failed_at = NOON.astimezone(UTC).replace(tzinfo=None)  # 11:00 UTC

    with TestClient(app, base_url="http://127.0.0.1") as client:
        failure = f"/api/browser/pages/{offer_id}/failure"
        assert client.post(failure, json={"status": 403}, headers=EXTENSION).status_code == 204
        _scan(data_dir, failed_at - timedelta(minutes=1), failed_at + timedelta(minutes=1))
        during = client.get("/api/browser/pages", headers=EXTENSION).json()
        _scan(data_dir, failed_at + timedelta(minutes=2), None)  # the next one, still running
        after = client.get("/api/browser/pages", headers=EXTENSION).json()

    assert during == []
    assert after == [{"offer_id": offer_id, "url": JOBTEASER}]


def test_a_page_that_failed_before_the_last_scan_started_is_listed(data_dir: Path, app: FastAPI):
    (offer_id,) = _seed(data_dir, JOBTEASER)
    failed_at = NOON.astimezone(UTC).replace(tzinfo=None)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        failure = f"/api/browser/pages/{offer_id}/failure"
        assert client.post(failure, json={"status": 403}, headers=EXTENSION).status_code == 204
        _scan(data_dir, failed_at + timedelta(seconds=1), failed_at + timedelta(minutes=2))
        listed = client.get("/api/browser/pages", headers=EXTENSION).json()

    assert listed == [{"offer_id": offer_id, "url": JOBTEASER}]


LINKEDIN = "https://www.linkedin.com/jobs/view/4100000000"
CLOSED_PAGE = "<main>Data engineer. Cette offre a expiré.</main>"
OPEN_PAGE = "<main>Data engineer. Envoyez votre candidature.</main>"


@pytest.mark.parametrize("state", ["triaged", "later"])
def test_the_waiting_offers_of_linkedin_and_jobteaser_are_listed_with_the_new_ones(
    data_dir: Path, app: FastAPI, state: str
):
    jobteaser, linkedin, _ = _seed(data_dir, JOBTEASER, LINKEDIN, SITE, state=state)
    (fresh,) = _seed(data_dir, f"{JOBTEASER}-2")  # new: described, as before

    with TestClient(app, base_url="http://127.0.0.1") as client:
        listed = client.get("/api/browser/pages", headers=EXTENSION).json()

    assert listed == [
        {"offer_id": fresh, "url": f"{JOBTEASER}-2"},
        {"offer_id": jobteaser, "url": JOBTEASER},
        {"offer_id": linkedin, "url": LINKEDIN},
    ]


def test_a_waiting_jobteaser_offer_whose_page_says_it_expired_is_set_aside_as_closed(
    data_dir: Path, app: FastAPI
):
    (offer_id,) = _seed(data_dir, JOBTEASER, state="triaged")
    path = f"/api/browser/pages/{offer_id}"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        sent = client.post(path, json={"html": CLOSED_PAGE}, headers=EXTENSION)
        listed = client.get("/api/browser/pages", headers=EXTENSION).json()
        again = client.post(path, json={"html": CLOSED_PAGE}, headers=EXTENSION)

    assert sent.status_code == 204
    offer = _offers(data_dir)[offer_id]
    assert (offer.state, offer.screened_rule) == ("screened_out", "closed")
    assert offer.closed_at == NOON.astimezone(UTC).replace(tzinfo=None)
    assert (listed, again.status_code) == ([], 409)  # never read again, never moved twice


def test_a_waiting_linkedin_offer_whose_page_says_applications_are_no_longer_accepted_leaves_review(
    data_dir: Path, app: FastAPI
):
    (offer_id,) = _seed(data_dir, LINKEDIN, state="triaged")
    page = "<main>Data engineer. Les candidatures ne sont plus acceptées</main>"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": page}, headers=EXTENSION)

    assert sent.status_code == 204
    offer = _offers(data_dir)[offer_id]
    assert (offer.state, offer.screened_rule) == ("screened_out", "closed")
    assert offer.closed_at == NOON.astimezone(UTC).replace(tzinfo=None)


def test_a_waiting_linkedin_offer_whose_page_is_open_stays_and_waits_24_hours(
    data_dir: Path, app: FastAPI, now: list[datetime]
):
    (offer_id,) = _seed(data_dir, LINKEDIN, state="later")

    with TestClient(app, base_url="http://127.0.0.1") as client:
        path = f"/api/browser/pages/{offer_id}"
        sent = client.post(path, json={"html": OPEN_PAGE}, headers=EXTENSION)
        now[0] = NOON + timedelta(hours=23)
        before = client.get("/api/browser/pages", headers=EXTENSION).json()
        now[0] = NOON + timedelta(hours=25)
        after = client.get("/api/browser/pages", headers=EXTENSION).json()

    assert sent.status_code == 204
    assert (_offers(data_dir)[offer_id].state, before) == ("later", [])
    assert after == [{"offer_id": offer_id, "url": LINKEDIN}]


@pytest.mark.parametrize("url", [JOBTEASER, LINKEDIN])
def test_a_failed_read_of_a_waiting_offer_is_recorded_and_asked_again_after_24_hours(
    data_dir: Path, app: FastAPI, now: list[datetime], url: str
):
    (offer_id,) = _seed(data_dir, url, state="triaged")
    failure = f"/api/browser/pages/{offer_id}/failure"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        failed = client.post(failure, json={"status": 500}, headers=EXTENSION)
        retried = client.post(failure, json={"status": 500}, headers=EXTENSION)
        now[0] = NOON + timedelta(hours=23)
        before = client.get("/api/browser/pages", headers=EXTENSION).json()
        now[0] = NOON + timedelta(hours=25)
        after = client.get("/api/browser/pages", headers=EXTENSION).json()

    assert (failed.status_code, retried.status_code) == (204, 409)  # a retry changes nothing
    offer = _offers(data_dir)[offer_id]
    assert (offer.state, offer.detail_error) == ("triaged", "the page answered HTTP 500")
    assert offer.detail_failed_at == NOON.astimezone(UTC).replace(tzinfo=None)
    assert (before, after) == ([], [{"offer_id": offer_id, "url": url}])


def test_a_good_read_after_a_failed_one_clears_the_error(
    data_dir: Path, app: FastAPI, now: list[datetime]
):
    (offer_id,) = _seed(data_dir, LINKEDIN, state="triaged")
    path = f"/api/browser/pages/{offer_id}"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.post(f"{path}/failure", json={}, headers=EXTENSION)
        assert _offers(data_dir)[offer_id].detail_error == "the page was not fetched"
        now[0] = NOON + timedelta(hours=25)
        client.post(path, json={"html": OPEN_PAGE}, headers=EXTENSION)

    assert _offers(data_dir)[offer_id].detail_error is None


@pytest.mark.parametrize("status", [404, 410])
def test_a_waiting_offer_the_site_took_down_is_set_aside_as_closed(
    data_dir: Path, app: FastAPI, status: int
):
    (offer_id,) = _seed(data_dir, LINKEDIN, state="triaged")
    path = f"/api/browser/pages/{offer_id}/failure"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        sent = client.post(path, json={"status": status}, headers=EXTENSION)

    assert sent.status_code == 204
    offer = _offers(data_dir)[offer_id]
    assert (offer.state, offer.screened_rule) == ("screened_out", "closed")
    assert offer.detail_error is None


@pytest.mark.parametrize(
    ("url", "state"), [(SITE, "triaged"), (LINKEDIN, "described"), (LINKEDIN, "screened_out")]
)
def test_a_page_for_an_offer_the_extension_is_not_to_read_is_refused(
    data_dir: Path, app: FastAPI, url: str, state: str
):
    (offer_id,) = _seed(data_dir, url, state=state)
    path = f"/api/browser/pages/{offer_id}"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        sent = client.post(path, json={"html": CLOSED_PAGE}, headers=EXTENSION)
        failed = client.post(f"{path}/failure", json={"status": 404}, headers=EXTENSION)

    assert (sent.status_code, failed.status_code) == (409, 409)
    offer = _offers(data_dir)[offer_id]
    assert (offer.state, offer.closed_at) == (state, None)


STAFF_URL = (
    "https://givre-energie.wd3.myworkdayjobs.com/fr-FR/Careers/details/"
    "PMO-IA---Chief-of-Staff--H-F-_R0000001-2"
)


def _page_titled(title: str) -> str:
    posting = json.dumps({**POSTING, "title": title})
    return f'<script type="application/ld+json">{posting}</script>'


def test_a_manual_offer_whose_url_holds_a_screened_word_is_listed_read_described_and_triaged(
    data_dir: Path, app: FastAPI
):
    (offer_id,) = _seed(data_dir, STAFF_URL, title=STAFF_URL)  # the URL is the title until read
    page = _page_titled("Ingénieur IA (H/F)")

    with TestClient(app, base_url="http://127.0.0.1") as client:
        listed = client.get("/api/browser/pages", headers=EXTENSION).json()
        sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": page}, headers=EXTENSION)

    assert [item["offer_id"] for item in listed] == [offer_id]
    assert sent.status_code == 204
    offer = _offers(data_dir)[offer_id]
    assert (offer.state, offer.title, offer.screened_rule) == (
        "triaged",
        "Ingénieur IA (H/F)",
        None,
    )


def test_a_manual_offer_whose_page_title_holds_a_screened_word_is_set_aside_once_read(
    data_dir: Path, app: FastAPI
):
    (offer_id,) = _seed(data_dir, STAFF_URL, title=STAFF_URL)
    page = _page_titled("Staff engineer")

    with TestClient(app, base_url="http://127.0.0.1") as client:
        sent = client.post(f"/api/browser/pages/{offer_id}", json={"html": page}, headers=EXTENSION)

    assert sent.status_code == 204
    offer = _offers(data_dir)[offer_id]
    assert (offer.state, offer.screened_rule) == ("screened_out", "title_word:Staff")
    assert offer.description  # read, and kept for the candidate who rescues it


def test_an_offer_whose_title_is_known_is_set_aside_before_its_page_is_read(
    data_dir: Path, app: FastAPI
):
    (offer_id,) = _seed(data_dir, STAFF_URL, title="Chief of Staff")

    with TestClient(app, base_url="http://127.0.0.1") as client:
        listed = client.get("/api/browser/pages", headers=EXTENSION).json()

    assert listed == []
    offer = _offers(data_dir)[offer_id]
    assert (offer.state, offer.screened_rule, offer.description) == (
        "screened_out", "title_word:Staff", None,
    )  # fmt: skip
