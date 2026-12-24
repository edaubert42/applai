"""An offer whose page does not give the whole ad gets it from its ATS's public API."""

import contextlib
import html
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from extension_pages import CARD, EXTENSION, EXTENSION_ID, NOON
from fastapi.testclient import TestClient
from helpers import add_offer
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.chrome.extension import shipped_extension_version
from applai.database import open_database
from applai.models import Offer, OfferState, Scan
from applai.offers.closed import check_closed, read_in_browser
from applai.offers.triage import TRIAGE_MODEL
from applai.watch.details import PageError, describe_offer, describe_offers
from applai.watch.scan import Watch

FORM = "<main><p>Alerte emploi. Envoyez votre candidature.</p></main>"
AD = "Pivoine Analytics relie les catalogues des bibliothèques. " * 3
AD_HTML = f"<p>{AD}</p><ul><li>Python</li></ul>"
UUID = "0f6b1c1e-1111-2222-3333-444455556666"
GREENHOUSE = "https://job-boards.greenhouse.io/pivoine/jobs/41"
API = "https://boards-api.greenhouse.io/v1/boards/pivoine/jobs/41"
ANSWER = {"title": "Data engineer", "content": html.escape(AD_HTML)}
ATS: dict[str, tuple[str, str, dict[str, Any]]] = {
    "greenhouse": ("https://job-boards.eu.greenhouse.io/pivoine/jobs/41/", API, ANSWER),
    "lever": (
        f"https://jobs.lever.co/pivoine/{UUID}/apply",
        f"https://api.lever.co/v0/postings/pivoine/{UUID}",
        {
            "description": AD_HTML,
            "lists": [{"text": "Profil", "content": "<li>SQL</li>"}],
            "additional": "<p>Télétravail.</p>",
        },
    ),
    "lever_eu": (
        f"https://jobs.eu.lever.co/pivoine/{UUID}",
        f"https://api.eu.lever.co/v0/postings/pivoine/{UUID}",
        {"description": AD_HTML},
    ),
    "smartrecruiters": (
        "https://jobs.smartrecruiters.com/Pivoine/7439-data-engineer",
        "https://api.smartrecruiters.com/v1/companies/Pivoine/postings/7439",
        {
            "jobAd": {
                "sections": {
                    "jobDescription": {"title": "Missions", "text": AD_HTML},
                    "videos": {"urls": []},
                }
            }
        },
    ),
    "recruitee": (
        "https://pivoine.recruitee.com/fr/o/data-engineer",
        "https://pivoine.recruitee.com/api/offers/data-engineer",
        {"offer": {"description": AD_HTML, "requirements": "<p>SQL</p>"}},
    ),
    "workable": (
        "https://apply.workable.com/pivoine/j/A1B2C3",
        "https://apply.workable.com/api/v2/accounts/pivoine/jobs/A1B2C3",
        {"description": AD_HTML, "requirements": "<p>SQL</p>", "benefits": None},
    ),
}


class Network:
    """The pages and API answers served, 404 for the others, and the URLs asked."""

    def __init__(self, pages: dict[str, tuple[int, str]]) -> None:
        self.pages, self.asked = pages, list[str]()
        self.http = httpx2.Client(transport=httpx2.MockTransport(self._serve))

    def _serve(self, request: httpx2.Request) -> httpx2.Response:
        self.asked.append(url := str(request.url))
        status, text = self.pages.get(url, (404, ""))
        if status == 0:
            raise httpx2.ReadTimeout("slow", request=request)
        return httpx2.Response(status, text=text)


def _describe(engine: Engine, data_dir: Path, url: str, net: Network) -> Offer:
    with Session(engine, expire_on_commit=False) as session:
        offer_id = add_offer(engine, url)
        offer = session.get_one(Offer, offer_id)
        with contextlib.suppress(PageError):
            describe_offer(session, offer, data_dir, net.http)
        session.commit()
        session.refresh(offer)
        return offer


@pytest.mark.parametrize(
    ("shown", "from_page"), [("Nos produits.</p><p>Vos missions", True), ("Autre", False)]
)
def test_a_posting_cut_with_glued_words_is_found_in_the_page_without_its_spaces(
    engine: Engine, tmp_path: Path, shown: str, from_page: bool
):
    posting = {"@type": "JobPosting", "description": "Nos produits.Vos missions"}
    script = f'<script type="application/ld+json">{json.dumps(posting)}</script>'
    net = Network({GREENHOUSE: (200, f"{script}<main><p>{shown}</p><p>Profil.</p></main>")})

    offer = _describe(engine, tmp_path, GREENHOUSE, net)

    expected = "Nos produits.\nVos missions\nProfil." if from_page else posting["description"]
    assert offer.description == expected
    assert API not in net.asked


@pytest.mark.parametrize("ats", ATS)
def test_a_page_with_no_posting_gets_the_longer_text_of_its_atss_api(
    engine: Engine, tmp_path: Path, ats: str
):
    url, api, answer = ATS[ats]
    net = Network({url: (200, FORM), api: (200, json.dumps(answer))})

    offer = _describe(engine, tmp_path, url, net)

    assert (offer.state, offer.detail_error) == ("described", None)
    assert AD.strip() in (offer.description or "") and "<" not in (offer.description or "")
    second = url + "?page=2"
    net.pages[second] = (200, f"<main>{AD_HTML * 3}</main>")
    again = _describe(engine, tmp_path, second, net)
    assert (again.description or "").count("Python") == 3


@pytest.mark.parametrize("page", [(500, ""), (200, "<body></body>")])
def test_a_page_that_fails_or_has_no_text_is_described_by_the_api(
    engine: Engine, tmp_path: Path, page: tuple[int, str]
):
    net = Network({GREENHOUSE: page, API: (200, json.dumps(ANSWER))})

    offer = _describe(engine, tmp_path, GREENHOUSE, net)

    assert (offer.state, offer.title, offer.detail_error) == ("described", "Data engineer", None)
    assert AD.strip() in (offer.description or "")


@pytest.mark.parametrize("status", [404, 410])
def test_a_removed_page_asks_no_api(engine: Engine, tmp_path: Path, status: int):
    net = Network({GREENHOUSE: (status, ""), API: (200, json.dumps(ANSWER))})

    offer = _describe(engine, tmp_path, GREENHOUSE, net)

    assert (offer.state, offer.detail_error) == ("new", f"the page answered HTTP {status}")
    assert net.asked == [GREENHOUSE]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ((0, ""), "the offer's API did not answer in time"),
        ((404, ""), "the offer's API answered HTTP 404"),
        ((200, "<html>"), "the offer's API gave no JSON"),
        ((200, '{"content": ""}'), "the offer's API gave no text"),
    ],
)
def test_a_failing_api_keeps_the_pages_text_and_says_why(
    engine: Engine, tmp_path: Path, answer: tuple[int, str], reason: str
):
    net = Network({GREENHOUSE: (200, FORM), API: answer})

    offer = _describe(engine, tmp_path, GREENHOUSE, net)

    assert (offer.state, offer.detail_error) == ("described", reason)
    assert offer.description == "Alerte emploi. Envoyez votre candidature."
    assert offer.detail_failed_at is not None


def test_a_failing_page_and_a_failing_api_keep_the_pages_error(engine: Engine, tmp_path: Path):
    offer = _describe(engine, tmp_path, GREENHOUSE, Network({GREENHOUSE: (403, "")}))

    assert (offer.state, offer.detail_error) == ("new", "the page answered HTTP 403")


def test_a_closed_page_is_set_aside_and_the_daily_check_asks_no_api(engine: Engine, tmp_path: Path):
    closed = "<main>Offre expirée</main>"
    waiting = GREENHOUSE + "?2"
    net = Network({GREENHOUSE: (200, closed), waiting: (200, FORM)})
    net.pages[API] = (200, json.dumps(ANSWER))

    offer = _describe(engine, tmp_path, GREENHOUSE, net)
    with Session(engine) as session, session.begin():
        offer_fields = {"title": "Data engineer", "company": "Pivoine Analytics"}
        session.add(Offer(user_id=1, url=waiting, state=OfferState.TRIAGED, **offer_fields))
    check_closed(engine, net.http, NOON.replace(tzinfo=None))

    assert (offer.state, offer.screened_rule) == ("screened_out", "closed")
    assert waiting in net.asked and API not in net.asked


def test_the_scan_asks_the_api(engine: Engine, tmp_path: Path):
    offer_id = add_offer(engine, GREENHOUSE)
    net = Network({GREENHOUSE: (200, FORM), API: (200, json.dumps(ANSWER))})

    with Session(engine) as session:
        assert describe_offers(session, tmp_path, net.http).errors == []
        assert AD.strip() in (session.get_one(Offer, offer_id).description or "")


def _app(root: Path, net: Network) -> TestClient:
    write_profile_without_cv_sources(root)
    (root / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
    runner = AgentRunner(FakeBackend([AgentResult(output=CARD, usage=usage)]))
    watch = Watch(net.http, runner, None)
    app = create_app(root, frontend_dir=root / "none", watch=watch, clock=lambda: NOON)
    return TestClient(app, base_url="http://127.0.0.1")


def _stored(root: Path) -> Offer:
    engine = open_database(root)
    with Session(engine, expire_on_commit=False) as session:
        offer = session.scalars(select(Offer)).one()
    engine.dispose()
    return offer


def _add(root: Path, url: str) -> int:
    engine = open_database(root)
    offer_id = add_offer(engine, url)
    engine.dispose()
    return offer_id


NAMED = '<div itemprop="hiringOrganization"><b itemprop="name">Pivoine Analytics</b></div>'


def _come_in(client: TestClient, root: Path, way: str) -> None:
    """The offer comes in this way, from a page without the ad."""
    if way == "by-hand":
        sent = client.post("/api/by-hand", json={"url": GREENHOUSE})
    elif way == "copilot":
        choices = {"tab_id": 1, "language": "fr", "photo": "auto"}
        click = {"url": GREENHOUSE, "html": NAMED, **choices}
        sent = client.post("/api/browser/copilot", json=click, headers=EXTENSION)
    elif way == "google":
        google = "https://www.google.com/search?q=Data+engineer&udm=8&htidocid=abc123"
        link = f'<a href="{GREENHOUSE}">Postuler sur Greenhouse</a>'
        card = f"<ul><li><h2>Data engineer</h2><div>Pivoine Analytics</div>{link}</li></ul>"
        path = f"/api/browser/pages/{_add(root, google)}"
        sent = client.post(path, json={"html": card}, headers=EXTENSION)
    else:  # the extension's own page
        path = f"/api/browser/pages/{_add(root, ATS['workable'][0])}"
        sent = client.post(path, json={"html": NAMED}, headers=EXTENSION)
    assert sent.is_success


@pytest.mark.parametrize("up", [True, False])
@pytest.mark.parametrize("way", ["by-hand", "google", "extension", "copilot"])
def test_each_way_in_asks_the_api_and_says_why_it_failed(tmp_path: Path, way: str, up: bool):
    net = Network({GREENHOUSE: (200, NAMED)})
    if up:
        net.pages |= {API: (200, json.dumps(ANSWER))}
        net.pages[ATS["workable"][1]] = (200, json.dumps(ATS["workable"][2]))

    with _app(tmp_path, net) as client:
        _come_in(client, tmp_path, way)

    offer = _stored(tmp_path)
    assert (AD.strip() in (offer.description or "")) == up
    assert offer.detail_error == (None if up else "the offer's API answered HTTP 404")


def test_a_url_added_by_hand_that_the_extension_reads_is_described_by_the_api(tmp_path: Path):
    url, api, answer = ATS["workable"]

    with _app(tmp_path, Network({api: (200, json.dumps(answer))})) as client:
        assert client.post("/api/by-hand", json={"url": url}).status_code == 201

    assert AD.strip() in (_stored(tmp_path).description or "")


def test_an_extension_read_page_by_hand_with_a_failing_api_asks_for_its_text(tmp_path: Path):
    with _app(tmp_path, Network({})) as client:
        added = client.post("/api/by-hand", json={"url": ATS["workable"][0]})

    assert added.status_code == 422


@pytest.mark.parametrize("sent", [{"html": "<body></body>"}, {"status": 500}])
def test_a_page_the_extension_sends_is_described_by_the_api_before_its_alert(
    tmp_path: Path, sent: dict[str, object]
):
    url, api, answer = ATS["workable"]
    net = Network({api: (200, json.dumps(answer))})

    with _app(tmp_path, net) as client:
        path = f"/api/browser/pages/{_add(tmp_path, url)}"
        path += "/failure" if "status" in sent else ""
        assert client.post(path, json=sent, headers=EXTENSION).status_code == 204

    offer = _stored(tmp_path)
    assert AD.strip() in (offer.description or "")
    assert (offer.detail_error, offer.page_failures) == (None, 0)


@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("how", ["http", "browser"])
def test_the_daily_check_keeps_why_the_api_failed_unless_closed(
    engine: Engine, how: str, closed: bool
):
    reason, page = "the offer's API gave no text", "Offre expirée" if closed else "Formulaire"
    now = NOON.replace(tzinfo=None)
    fields = {"title": "Data engineer", "company": "Pivoine Analytics", "detail_error": reason}
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=GREENHOUSE, state=OfferState.TRIAGED, **fields)
        session.add(offer)
        session.flush()
        offer_id = offer.id

    if how == "http":
        check_closed(engine, Network({GREENHOUSE: (200, f"<main>{page}</main>")}).http, now)
    with Session(engine) as session, session.begin():
        offer = session.get_one(Offer, offer_id)
        if how == "browser":
            read_in_browser(session, offer, f"<main>{page}</main>", now)
        assert offer.detail_error == (None if closed else reason)


def test_an_api_failing_after_a_page_failure_turns_the_source_red_with_its_hint(tmp_path: Path):
    engine = open_database(tmp_path)
    offer_id = add_offer(engine, ATS["workable"][0])
    with Session(engine) as session, session.begin():
        offer = session.get_one(Offer, offer_id)
        offer.source, offer.page_failed_at = "alert_wttj", datetime(2020, 1, 1)
        session.add(Scan(user_id=1, by_hand=False, started_at=datetime(2021, 1, 1)))
    engine.dispose()

    with _app(tmp_path, Network({})) as client:
        version = ".".join(map(str, shipped_extension_version()))
        headers = EXTENSION | {"X-ApplAI-Extension": version}
        client.post(f"/api/browser/pages/{offer_id}", json={"html": NAMED}, headers=headers)
        client.get("/api/browser/pages", headers=headers)
        sites = {row["id"]: row for row in client.get("/api/services").json()["sites"]}

    for row in (sites["alert_wttj"], sites["extension"]):
        assert (row["state"], row["hint"]) == ("red", "ats_api_extension")


def test_the_copilots_click_still_refuses_a_page_naming_no_company(tmp_path: Path):
    click = {"url": GREENHOUSE, "html": FORM, "tab_id": 1, "language": "fr", "photo": "auto"}

    with _app(tmp_path, Network({API: (200, json.dumps(ANSWER))})) as client:
        answered = client.post("/api/browser/copilot", json=click, headers=EXTENSION)

    assert answered.status_code == 404
