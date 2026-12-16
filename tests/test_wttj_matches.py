"""Welcome to the Jungle's matches page, read by the extension during a scan: the real app."""

import threading
from datetime import UTC
from pathlib import Path

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_browser import CARD, EXTENSION, EXTENSION_ID, NOON, PAGE

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import Offer, Scan
from applai.offers.triage import TRIAGE_MODEL
from applai.watch.scan import Watch
from applai.watch.wttj import Match, add_matches, read_matches

WTTJ = "https://www.welcometothejungle.com"
MATCHES = f"{WTTJ}/fr/jobs-matches"
HELD = "https://jobs.example.org/givre-energie/held"  # a page the scan waits on, while it runs
COMPANIES = ["Ferrolis", "Givre", "Pivoine", "Ardoise", "Brume", "Cèdre", "Dune", "Écorce",
             "Falaise", "Genêt", "Houle", "Iris", "Jade", "Lagune", "Mistral", "Nacre", "Opale",
             "Prisme", "Quartz", "Ressac"]  # fmt: skip
SIGNED_OUT = "<html><body><h1>Parlez-nous de vous</h1><a href='/fr/signin'>Se connecter</a></body>"


def _card(n: int, company: str) -> str:
    """One card as the matches page lays it out (its hashed classes left out)."""
    link = (f'<a href="/fr/companies/{company.lower()}/jobs/data-engineer_lyon?q=1">'
            f"Data Engineer</a><p>{company}</p>")  # fmt: skip
    tags = "".join(f'<div data-testid="job-card-tag-{tag}"><svg></svg><span>{text}</span></div>'
                   for tag, text in (("contract-type", "CDI"), ("remote", "Télétravail"),
                                     ("location", "Lyon"), ("sector-Tech", "Tech")))  # fmt: skip
    return (f'<div data-testid="job-card-{n}"><div><div><div><img alt="{company} logo"><div>{link}'
            f"</div></div><div>{link}</div><div><p>Capteurs connectés.</p><div>{tags}</div></div>"
            "</div><button>Enregistrer</button><button>Pas pour moi</button><p>5 novembre</p>"
            "</div></div>")  # fmt: skip


def _page(number: int) -> str:
    """Page 1 or 2 of the matches, 10 cards each; page 2 is the last."""
    cards = "".join(_card(n, c) for n, c in enumerate(COMPANIES[(number - 1) * 10 :][:10], 1))
    last = " disabled" if number == 2 else ""
    pager = f'<button data-testid="job-list-pagination-arrow-next"{last}></button>'
    return f'<html><body><div data-testid="job-list-pagination">{pager}</div>{cards}</body></html>'


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    write_profile_without_cv_sources(tmp_path)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    monkeypatch.delenv("APPLAI_MS_CLIENT_ID", raising=False)
    return tmp_path


class Network:
    """Every offer page answers PAGE, or status for those in failing; HELD waits for release."""

    def __init__(self) -> None:
        self.reached, self.release = threading.Event(), threading.Event()
        self.failing: set[str] = set()
        self.status = 500

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url == HELD:
            self.reached.set()
            assert self.release.wait(10)
            return httpx2.Response(500)  # the offer stays new for the next scan
        status = self.status if url in self.failing else 200
        return httpx2.Response(status, text=PAGE, headers={"Content-Type": "text/html"})


@pytest.fixture
def network() -> Network:
    return Network()


@pytest.fixture
def app(data_dir: Path, network: Network) -> FastAPI:
    usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
    runner = AgentRunner(FakeBackend([AgentResult(output=CARD, usage=usage)] * 40))
    http = httpx2.Client(transport=httpx2.MockTransport(network))
    watch = Watch(http=http, runner=runner, ms_client_id=None)
    return create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)


def _seed(data_dir: Path, *rows: Offer | Scan) -> None:
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        session.add_all(rows)
    engine.dispose()


def _done() -> Scan:
    """Today's 08:30 scan, done: none runs at startup."""
    at = NOON.replace(hour=8, minute=31).astimezone(UTC).replace(tzinfo=None)
    return Scan(user_id=1, by_hand=False, started_at=at, finished_at=at, new_offers=0, errors=[])


def _offers(data_dir: Path) -> list[Offer]:
    engine = open_database(data_dir)
    with Session(engine) as session:
        offers = list(session.scalars(select(Offer).order_by(Offer.id)))
    engine.dispose()
    return offers


def _sent(client: TestClient, page: int, html: str, url: str = "") -> dict[str, object]:
    """Page page of the extension's round; url: the page read, by default page page of the new."""
    url = url or f"{MATCHES}?published_since=last_3d&page={page}"
    body = {"page": page, "url": url, "html": html}
    answer = client.post("/api/browser/wttj-matches", json=body, headers=EXTENSION)
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_a_matches_page_gives_its_ten_offers():
    page = read_matches(_page(1))

    assert len(page.matches) == 10
    first = page.matches[0]
    assert first.url == f"{WTTJ}/fr/companies/ferrolis/jobs/data-engineer_lyon"
    assert (first.title, first.company) == ("Data Engineer", "Ferrolis")
    assert (first.location, first.contract) == ("Lyon", "CDI")
    assert [m.company for m in page.matches] == list(COMPANIES[:10])
    assert page.has_next and not read_matches(_page(2)).has_next


def test_pages_1_and_2_make_20_new_offers_then_none_read_again(data_dir: Path, app: FastAPI):
    _seed(data_dir, _done())

    with TestClient(app, base_url="http://127.0.0.1") as client:
        first, second = _sent(client, 1, _page(1)), _sent(client, 2, _page(2))
        again = [_sent(client, 1, _page(1)), _sent(client, 2, _page(2))]

    assert first == {"new_offers": 10, "next_page": f"{MATCHES}?published_since=last_3d&page=2"}
    seen = f"{MATCHES}/seen?published_since=last_3d&page=1"
    assert second == {"new_offers": 10, "next_page": seen}  # its next button is disabled
    assert [answer["new_offers"] for answer in again] == [0, 0]
    offers = _offers(data_dir)
    assert len(offers) == 20
    assert {offer.source for offer in offers} == {"alert_wttj"}
    assert {offer.state for offer in offers} == {"new"}  # the extension reads their pages


def test_a_card_already_known_from_linkedin_creates_no_offer(data_dir: Path, app: FastAPI):
    linkedin = "https://www.linkedin.com/jobs/view/4100000001"
    known = Offer(user_id=1, url=linkedin, title="Data engineer (H/F)", company="FERROLIS",
                  source="alert_linkedin", state="triaged")  # fmt: skip
    _seed(data_dir, _done(), known)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        answer = _sent(client, 1, _page(1))

    assert answer["new_offers"] == 9
    companies = [offer.company for offer in _offers(data_dir)]
    assert companies.count("Ferrolis") + companies.count("FERROLIS") == 1


def test_a_card_on_workday_known_under_another_of_its_urls_creates_no_offer(data_dir: Path):
    host = "https://exemple.wd3.myworkdayjobs.com"
    stored = f"{host}/de-DE/Exemple_Careers/job/Data-Engineer_REQ-100"
    known = Offer(user_id=1, url=stored, title="Stagiaire Data", company="Exemple",
                  state="triaged")  # fmt: skip
    seen = Match(f"{host}/en-US/exemple_careers/job/Paris/Data-Engineer_REQ-100/apply",
                 "Data Engineer", "Exemple")  # fmt: skip
    new = Match(f"{host}/en-US/Exemple_Careers/job/Paris/Data-Engineer_REQ-101", "Data", "Exemple")
    _seed(data_dir, known)
    engine = open_database(data_dir)
    with Session(engine) as session:
        added = add_matches(session, [seen, new], NOON)
        session.commit()
    engine.dispose()

    assert len(added) == 1
    assert [offer.url for offer in _offers(data_dir)] == [stored, new.url]


@pytest.mark.parametrize(
    ("html", "code"),
    [(SIGNED_OUT, "wttj_signed_out"), ("<html><body>Vos offres</body></html>", "wttj_no_card")],
)
def test_a_page_without_card_records_why_and_the_next_scan_reads_again(
    data_dir: Path, network: Network, app: FastAPI, html: str, code: str
):
    _seed(data_dir, Offer(user_id=1, url=HELD, title="Data engineer", company="Givre Énergie"))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert network.reached.wait(10)  # the startup scan runs, held on an offer's page
        asked = client.get("/api/browser/wttj-matches", headers=EXTENSION).json()
        answer = _sent(client, 1, html)
        asked_again = client.get("/api/browser/wttj-matches", headers=EXTENSION).json()
        network.release.set()
        app.state.scanner.wait()
        errors = client.get("/api/scan").json()["last_scan"]["errors"]
        after = client.get("/api/browser/wttj-matches", headers=EXTENSION).json()
        network.reached.clear()
        network.release.clear()
        assert client.post("/api/scan").status_code == 202  # the scan's errors allow it at once
        assert network.reached.wait(10)
        next_scan = client.get("/api/browser/wttj-matches", headers=EXTENSION).json()
        network.release.set()
        app.state.scanner.wait()

    assert asked == {"url": f"{MATCHES}?published_since=last_3d&page=1"}
    assert answer == {"new_offers": 0, "next_page": None}
    assert code in errors  # kept when the scan ended
    assert asked_again == after == {"url": None}  # a page answered waits for the next scan
    assert next_scan == {"url": f"{MATCHES}?published_since=last_3d&page=1"}
    assert [offer.url for offer in _offers(data_dir)] == [HELD]


def test_a_page_the_extension_could_not_read_is_recorded_and_waits_for_the_next_scan(
    data_dir: Path, network: Network, app: FastAPI
):
    _seed(data_dir, Offer(user_id=1, url=HELD, title="Data engineer", company="Givre Énergie"))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert network.reached.wait(10)
        failed = client.post("/api/browser/wttj-matches/failure", json={}, headers=EXTENSION)
        asked = client.get("/api/browser/wttj-matches", headers=EXTENSION).json()
        network.release.set()
        app.state.scanner.wait()
        errors = client.get("/api/scan").json()["last_scan"]["errors"]

    assert failed.status_code == 204
    assert asked == {"url": None}
    assert "wttj_not_read" in errors


def test_an_offer_page_is_left_to_the_extension_whatever_the_site_answers_over_http(
    data_dir: Path, network: Network, app: FastAPI
):
    _seed(data_dir, _done())
    network.status = 403  # CloudFront refuses every request of ours
    network.failing = {
        f"{WTTJ}/fr/companies/{c.lower()}/jobs/data-engineer_lyon" for c in COMPANIES
    }

    with TestClient(app, base_url="http://127.0.0.1") as client:
        first, again = _sent(client, 1, _page(1)), _sent(client, 1, _page(1))
        errors = client.get("/api/scan").json()["last_scan"]["errors"]
        listed = client.get("/api/browser/pages", headers=EXTENSION).json()

    assert (first["new_offers"], again["new_offers"]) == (10, 0)
    offers = _offers(data_dir)
    assert {(offer.state, offer.detail_error) for offer in offers} == {("new", None)}
    assert not any(error.startswith("Offer ") for error in errors)
    assert [page["offer_id"] for page in listed] == [offer.id for offer in offers]


def test_a_scan_that_ended_before_the_extension_asked_has_its_matches_read_once(
    data_dir: Path, app: FastAPI
):
    _seed(data_dir, _done())

    with TestClient(app, base_url="http://127.0.0.1") as client:
        asked = client.get("/api/browser/wttj-matches", headers=EXTENSION).json()
        _sent(client, 1, _page(1))
        asked_again = client.get("/api/browser/wttj-matches", headers=EXTENSION).json()

    assert asked == {"url": f"{MATCHES}?published_since=last_3d&page=1"}
    assert asked_again == {"url": None}


def test_the_matches_seen_then_saved_are_read_after_the_new_ones(data_dir: Path, app: FastAPI):
    _seed(data_dir, _done())
    seen, saved = (f"{MATCHES}/{kind}?published_since=last_3d&page=1" for kind in ("seen", "saved"))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        new = _sent(client, 1, _page(1))
        after_new = _sent(client, 2, _page(2))
        after_seen = _sent(client, 3, _page(2), seen)  # known already: the saved come next anyway
        after_saved = _sent(client, 4, _page(2), saved)

    assert new["next_page"] == f"{MATCHES}?published_since=last_3d&page=2"
    assert after_new["next_page"] == seen
    assert after_seen == {"new_offers": 0, "next_page": saved}
    assert after_saved == {"new_offers": 0, "next_page": None}  # the last list's last page


def test_a_card_the_candidate_opened_on_wttj_becomes_an_offer(data_dir: Path, app: FastAPI):
    _seed(data_dir, _done())
    seen = f"{MATCHES}/seen?published_since=last_3d&page=1"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        answer = _sent(client, 1, _page(2), seen)

    assert answer["new_offers"] == 10
    assert {offer.company for offer in _offers(data_dir)} == set(COMPANIES[10:])


@pytest.mark.parametrize("url", [
    f"{WTTJ}/fr/jobs?page=1",
    f"{MATCHES}?published_since=last_3d&page=1#more",  # only contains a matches page
    f"https://evil.example.org/?{MATCHES}?published_since=last_3d&page=1",
])  # fmt: skip
def test_a_page_off_the_matches_lists_is_refused(data_dir: Path, app: FastAPI, url: str):
    _seed(data_dir, _done())

    with TestClient(app, base_url="http://127.0.0.1") as client:
        body = {"page": 1, "url": url, "html": _page(1)}
        refused = client.post("/api/browser/wttj-matches", json=body, headers=EXTENSION)

    assert refused.status_code == 422
    assert _offers(data_dir) == []


def test_no_match_in_the_last_3_days_is_no_error_and_the_next_scan_reads_again(
    data_dir: Path, app: FastAPI
):
    _seed(data_dir, _done())
    empty = ('<html><body><div data-testid="job-list-empty-state">'
             "Aucun job ne correspond pour le moment.</div></body></html>")  # fmt: skip

    with TestClient(app, base_url="http://127.0.0.1") as client:
        answer = _sent(client, 1, empty)
        errors = client.get("/api/scan").json()["last_scan"]["errors"]
        asked_again = client.get("/api/browser/wttj-matches", headers=EXTENSION).json()

    seen = f"{MATCHES}/seen?published_since=last_3d&page=1"
    assert answer == {"new_offers": 0, "next_page": seen}  # the matches opened may be new
    assert errors == []
    assert asked_again == {"url": None}  # answered: the next scan reads it again
    assert _offers(data_dir) == []


def test_an_empty_saved_list_is_no_error(data_dir: Path, app: FastAPI):
    _seed(data_dir, _done())
    saved = f"{MATCHES}/saved?published_since=last_3d&page=1"
    empty = ('<html><body><div data-testid="saved-job-list-empty-state">'
             "Vous n'avez pas encore enregistré de job.</div></body></html>")  # fmt: skip

    with TestClient(app, base_url="http://127.0.0.1") as client:
        answer = _sent(client, 3, empty, saved)
        errors = client.get("/api/scan").json()["last_scan"]["errors"]

    assert answer == {"new_offers": 0, "next_page": None}
    assert errors == []


def test_the_second_page_of_the_seen_matches_is_read(data_dir: Path, app: FastAPI):
    _seed(data_dir, _done())
    seen = f"{MATCHES}/seen?published_since=last_3d&page="
    page = _page(1).replace('"job-list-pagination', '"seen-job-list-pagination')

    with TestClient(app, base_url="http://127.0.0.1") as client:
        answer = _sent(client, 2, page, seen + "1")

    assert answer == {"new_offers": 10, "next_page": seen + "2"}


def test_the_extension_reads_nothing_with_the_watch_off(data_dir: Path):
    _seed(data_dir, _done())
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=None, clock=lambda: NOON)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        asked = client.get("/api/browser/wttj-matches", headers=EXTENSION)

    assert asked.json() == {"url": None}
