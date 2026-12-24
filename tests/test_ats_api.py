"""An offer whose page does not give the whole ad gets it from its ATS's public API."""

import html
import json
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
from test_retriage import Setup

from applai.agents import AgentResult, AgentRunner, AgentSpec, FakeBackend, Usage
from applai.app import create_app
from applai.cli import main
from applai.database import open_database
from applai.models import Offer, OfferState
from applai.offers.closed import check_closed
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
        {"description": AD_HTML, "lists": [{"text": "Profil", "content": "<li>SQL</li>"}],
         "additional": "<p>Télétravail.</p>"},
    ),
    "lever_eu": (
        f"https://jobs.eu.lever.co/pivoine/{UUID}",
        f"https://api.eu.lever.co/v0/postings/pivoine/{UUID}",
        {"description": AD_HTML},
    ),
    "smartrecruiters": (
        "https://jobs.smartrecruiters.com/Pivoine/7439-data-engineer",
        "https://api.smartrecruiters.com/v1/companies/Pivoine/postings/7439",
        {"jobAd": {"sections": {"jobDescription": {"title": "Missions", "text": AD_HTML},
                                "videos": {"urls": []}}}},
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
}  # fmt: skip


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


def _describe(engine: Engine, data_dir: Path, url: str, net: Network, **how: str) -> Offer:
    with Session(engine, expire_on_commit=False) as session:
        offer_id = add_offer(engine, url)
        offer = session.get_one(Offer, offer_id)
        try:
            describe_offer(session, offer, data_dir, net.http, **how)
        except PageError:
            pass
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
    page = (f'<script type="application/ld+json">{json.dumps(posting)}</script>'
            f"<main><p>{shown}</p><p>Profil.</p></main>")  # fmt: skip
    net = Network({GREENHOUSE: (200, page)})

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
    long_page = f"<main>{AD_HTML * 3}</main>"
    net.pages[url] = (200, long_page)
    again = _describe(engine, tmp_path, url + "?page=2", Network({url + "?page=2": (200, long_page),
                                                                  api: net.pages[api]}))  # fmt: skip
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


def test_a_closed_page_is_set_aside_and_the_daily_check_asks_no_api(
    engine: Engine, tmp_path: Path
):
    closed = "<main>Offre expirée</main>"
    waiting = GREENHOUSE + "?2"
    net = Network({GREENHOUSE: (200, closed), waiting: (200, FORM)})
    net.pages[API] = (200, json.dumps(ANSWER))

    offer = _describe(engine, tmp_path, GREENHOUSE, net)
    with Session(engine) as session, session.begin():
        session.add(Offer(user_id=1, url=waiting, title="Data engineer", company="Pivoine",
                          state=OfferState.TRIAGED))  # fmt: skip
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
    app = create_app(root, frontend_dir=root / "none", clock=lambda: NOON,
                     watch=Watch(net.http, runner, None))  # fmt: skip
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


@pytest.mark.parametrize("url", [GREENHOUSE, ATS["workable"][0]])
def test_a_url_added_by_hand_is_described_by_the_api(tmp_path: Path, url: str):
    api, answer = (API, ANSWER) if url == GREENHOUSE else ATS["workable"][1:]
    net = Network({api: (200, json.dumps(answer))})
    net.pages[url] = (500, "")

    with _app(tmp_path, net) as client:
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


@pytest.mark.parametrize(("company", "status"), [("Pivoine Analytics", 202), (None, 404)])
def test_the_copilots_click_asks_the_api_and_still_refuses_a_page_naming_no_company(
    tmp_path: Path, company: str | None, status: int
):
    net = Network({API: (200, json.dumps(ANSWER))})
    page = f'<div itemprop="hiringOrganization"><b itemprop="name">{company}</b></div>'
    click = {"url": GREENHOUSE, "html": page if company else FORM, "tab_id": 1,
             "language": "fr", "photo": "auto"}  # fmt: skip

    with _app(tmp_path, net) as client:
        answered = client.post("/api/browser/copilot", json=click, headers=EXTENSION)

    assert answered.status_code == status
    if company:
        assert AD.strip() in (_stored(tmp_path).description or "")


def test_a_google_offers_link_is_described_by_the_api(tmp_path: Path):
    google = "https://www.google.com/search?q=Data+engineer&udm=8&htidocid=abc123"
    card = (f'<ul><li><h2>Data engineer</h2><div>Pivoine Analytics</div><a href="{GREENHOUSE}">'
            "Postuler sur Greenhouse</a></li></ul>")  # fmt: skip
    net = Network({GREENHOUSE: (200, FORM), API: (200, json.dumps(ANSWER))})

    with _app(tmp_path, net) as client:
        path = f"/api/browser/pages/{_add(tmp_path, google)}"
        assert client.post(path, json={"html": card}, headers=EXTENSION).status_code == 204

    assert AD.strip() in (_stored(tmp_path).description or "")


def test_retriage_short_text_triages_only_the_offers_whose_text_got_longer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setenv("APPLAI_DATA_DIR", str(tmp_path))
    setup = Setup(tmp_path)
    urls = [f"https://jobs.example.org/{n}" for n in ("longer", "same", "long")]
    longer, same, long = (
        setup.offer(url, description=text)
        for url, text in zip(urls, ("Court.", AD, "x" * 1000), strict=True)
    )
    workable = setup.offer(ATS["workable"][0])
    setup.pages |= dict.fromkeys(urls, 200)
    setup.texts |= {urls[0]: AD, urls[1]: AD.strip()}
    setup.answer(77)

    setup.retriage("--short-text")
    setup.retriage("--short-text")

    assert [setup.stored(i)[1].score for i in (longer, same, long, workable)] == [77, 40, 40, 40]
    assert len(setup.backend.specs) == 1 and urls[2] not in setup.fetched
    printed = capsys.readouterr().out
    assert "1 triaged again, 2 skipped, 0 failed" in printed
    assert "0 triaged again, 3 skipped, 0 failed" in printed


@pytest.mark.parametrize("option", [[], ["--short-text"]])
def test_retriage_with_a_failing_api_keeps_the_longer_text_until_a_retry_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, option: list[str]
):
    monkeypatch.setenv("APPLAI_DATA_DIR", str(tmp_path))
    setup = Setup(tmp_path)
    offer_id = setup.offer(GREENHOUSE, description=AD)
    net = Network({GREENHOUSE: (200, FORM)})
    command = ["retriage", *option]

    main(command, http=net.http, runner=AgentRunner(setup.backend))

    offer = setup.stored(offer_id)[0]
    assert (offer.description, offer.detail_error) == (AD, "the offer's API answered HTTP 404")
    assert offer.detail_failed_at is not None and setup.backend.specs == []

    net.pages[API] = (200, json.dumps(ANSWER))
    setup.answer(77)
    main(command, http=net.http, runner=AgentRunner(setup.backend))

    offer, triage = setup.stored(offer_id)
    assert (triage.score, offer.detail_error, net.asked.count(API)) == (77, None, 2)


def test_two_overlapping_short_text_runs_keep_the_first_longer_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("APPLAI_DATA_DIR", str(tmp_path))
    setup = Setup(tmp_path)
    url = "https://jobs.example.org/1"
    offer_id = setup.offer(url, description="Court.")
    setup.pages[url], setup.texts[url] = 200, AD
    setup.answer(71, 72)
    fake, started = setup.backend, list[int]()

    class SecondRunMeanwhile:
        def run(self, spec: AgentSpec) -> AgentResult:
            if not started:
                started.append(1)
                main(["retriage", "--short-text"], http=setup.http, runner=AgentRunner(fake))
            return fake.run(spec)

    main(["retriage", "--short-text"], http=setup.http, runner=AgentRunner(SecondRunMeanwhile()))

    offer, triage = setup.stored(offer_id)
    assert (offer.description, triage.score) == (AD.strip(), 71)
