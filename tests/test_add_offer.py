"""The candidate adds an offer by its URL: the real app, a real database."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import stored_offers
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import Application, Offer, Scan
from applai.offers.triage import TRIAGE_MODEL
from applai.watch.scan import Watch

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=ZoneInfo("Europe/Paris"))
EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
URL = "https://jobs.example.org/pivoine-analytics/data-engineer?utm_source=newsletter&ref=a%20b"
JOBTEASER = "https://ecole-des-tilleuls.jobteaser.com/fr/job-offers/4521-data-engineer"
POSTING = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Data engineer",
    "description": "<p>Givre Énergie mesure ses réseaux de chaleur. Python et SQL.</p>",
    "hiringOrganization": {"@type": "Organization", "name": "Givre Énergie"},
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
    "seniority": None, "hands_on": None, "sells": None, "trains": None, "ai_core": None,
}  # fmt: skip


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    write_profile_without_cv_sources(tmp_path)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    monkeypatch.delenv("APPLAI_MS_CLIENT_ID", raising=False)
    engine = open_database(tmp_path)
    with Session(engine) as session, session.begin():
        done = datetime(2026, 11, 20, 10, 0)  # UTC, after the 10:30 Paris slot: none at startup
        session.add(Scan(user_id=1, by_hand=False, started_at=done, finished_at=done,
                         new_offers=0, errors=[]))  # fmt: skip
    engine.dispose()
    return tmp_path


@pytest.fixture
def page() -> str:
    return PAGE


@pytest.fixture
def app(data_dir: Path, page: str) -> FastAPI:
    def serve(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, text=page, headers={"Content-Type": "text/html"})

    usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
    runner = AgentRunner(FakeBackend([AgentResult(output=CARD, usage=usage)]))
    http = httpx2.Client(transport=httpx2.MockTransport(serve))
    watch = Watch(http=http, runner=runner, ms_client_id=None)
    return create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)


def test_a_posted_url_is_stored_as_a_new_offer_with_origin_manual(data_dir: Path, app: FastAPI):
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post("/api/offers", json={"url": URL})

    [offer] = stored_offers(data_dir)
    assert response.status_code == 201
    assert response.json()["id"] == offer.id
    assert response.json()["added"] is True
    assert (offer.url, offer.state, offer.origin, offer.user_id) == (URL, "new", "manual", 1)


def test_the_same_url_posted_twice_is_one_offer_and_the_second_answer_names_it(
    data_dir: Path, app: FastAPI
):
    with TestClient(app, base_url="http://127.0.0.1") as client:
        first = client.post("/api/offers", json={"url": URL})
        second = client.post("/api/offers", json={"url": f"  {URL} "})

    [offer] = stored_offers(data_dir)
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"] == offer.id
    assert second.json()["added"] is False


MICRODATA_PAGE = (
    '<meta property="og:title" content="Data engineer">'
    '<div itemprop="hiringOrganization" itemscope><meta itemprop="name" content="Northwind"></div>'
    "<main><p>Python et SQL.</p></main>"
)


@pytest.mark.parametrize("page", [MICRODATA_PAGE])
def test_an_offer_whose_microdata_names_a_company_applied_to_is_already_applied(
    data_dir: Path, app: FastAPI
):
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        old = "https://jobs.example.org/old"
        earlier = Offer(user_id=1, url=old, title="Data engineer", company="Northwind")
        earlier.origin, earlier.state = "applai", "accepted"
        session.add(earlier)
        session.flush()
        session.add(Application(user_id=1, offer_id=earlier.id, state="sent"))
    engine.dispose()

    with TestClient(app, base_url="http://127.0.0.1") as client:
        added = client.post("/api/offers", json={"url": URL}).json()
        client.post("/api/scan")
        app.state.scanner.wait()

    [offer] = [offer for offer in stored_offers(data_dir) if offer.id == added["id"]]
    assert offer.company == "Northwind"
    assert (offer.state, offer.screened_rule) == ("screened_out", "already_applied")


@pytest.mark.parametrize(
    "url",
    ["http://jobs.example.org/data-engineer", "ftp://jobs.example.org/x", "javascript:alert(1)",
     "https://", "jobs.example.org/data-engineer", ""],
)  # fmt: skip
def test_a_url_that_is_not_https_is_refused_and_nothing_is_stored(
    data_dir: Path, app: FastAPI, url: str
):
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post("/api/offers", json={"url": url})

    assert response.status_code == 422
    assert stored_offers(data_dir) == []


def test_a_manual_offer_is_read_triaged_and_shown_in_to_review(data_dir: Path, app: FastAPI):
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.post("/api/offers", json={"url": URL})
        assert client.post("/api/scan").status_code == 202
        app.state.scanner.wait()
        cards = client.get("/api/review?view=to_review").json()

    assert [card["url"] for card in cards] == [URL]
    assert (cards[0]["title"], cards[0]["company"]) == ("Data engineer", "Givre Énergie")
    assert stored_offers(data_dir)[0].state == "triaged"


def test_a_manual_offer_on_an_extension_host_waits_for_the_extension(data_dir: Path, app: FastAPI):
    with TestClient(app, base_url="http://127.0.0.1") as client:
        added = client.post("/api/offers", json={"url": JOBTEASER}).json()
        pages = client.get("/api/browser/pages", headers=EXTENSION)

    assert pages.json() == [{"offer_id": added["id"], "url": JOBTEASER, "in_tab": False}]


def _workday(site: str) -> str:
    return f"https://nw.wd3.myworkdayjobs.com/en-US/{site}/job/Paris/Stage---Data_JOBREQ1"


def _company_after_the_extension_sends(data_dir: Path, app: FastAPI, site: str, html: str) -> str:
    with TestClient(app, base_url="http://127.0.0.1") as client:
        added = client.post("/api/offers", json={"url": _workday(site)}).json()
        sent = client.post(
            f"/api/browser/pages/{added['id']}", json={"html": html}, headers=EXTENSION
        )
    assert sent.status_code == 204
    [offer] = stored_offers(data_dir)
    return offer.company


TEXT_ONLY = "<main><p>Stage data. Python et SQL.</p></main>"


def test_a_workday_offer_whose_page_names_no_company_takes_it_from_its_site(
    data_dir: Path, app: FastAPI
):
    assert (
        _company_after_the_extension_sends(data_dir, app, "NorthwindCareers", TEXT_ONLY)
        == "Northwind"
    )


def test_a_workday_page_that_names_its_hiring_organization_keeps_that_name(
    data_dir: Path, app: FastAPI
):
    assert (
        _company_after_the_extension_sends(data_dir, app, "NorthwindCareers", PAGE)
        == "Givre Énergie"
    )


@pytest.mark.parametrize("site", ["External_Careers", "Search", "Careers", "Global"])
def test_a_workday_site_that_names_no_company_leaves_it_empty(
    data_dir: Path, app: FastAPI, site: str
):
    assert _company_after_the_extension_sends(data_dir, app, site, TEXT_ONLY) == ""


WATCH_LINKEDIN = "https://www.linkedin.com/comm/jobs/view/4100000001/"
PASTED_LINKEDIN = "https://www.linkedin.com/jobs/view/4100000001/"


def test_a_linkedin_offer_known_in_its_other_form_is_not_added_again(data_dir: Path, app: FastAPI):
    with TestClient(app, base_url="http://127.0.0.1") as client:
        first = client.post("/api/offers", json={"url": WATCH_LINKEDIN})
        second = client.post("/api/offers", json={"url": PASTED_LINKEDIN})

    [offer] = stored_offers(data_dir)
    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json() == {"id": offer.id, "url": WATCH_LINKEDIN, "state": "new", "added": False}


def test_two_forms_of_a_linkedin_offer_posted_at_once_leave_one_offer(data_dir: Path, app: FastAPI):
    forms = [WATCH_LINKEDIN, PASTED_LINKEDIN] * 3

    with TestClient(app, base_url="http://127.0.0.1") as client, ThreadPoolExecutor(6) as pool:
        calls = [pool.submit(client.post, "/api/offers", json={"url": url}) for url in forms]
        answers = [call.result(30) for call in calls]

    [offer] = stored_offers(data_dir)
    assert sorted(answer.status_code for answer in answers) == [200] * 5 + [201]
    assert {answer.json()["id"] for answer in answers} == {offer.id}
