"""A company's Glassdoor rating, read by the extension during a scan and shown on the cards: the
real app, the real database; only the pages Glassdoor would serve are fixtures."""

import base64
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from extension_pages import CARD, EXTENSION, NOON, PAGE
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import AgentRun, CompanyRating, Offer, Scan, Triage
from applai.offers.triage import TRIAGE_MODEL
from applai.watch.glassdoor import ratings, read_search
from applai.watch.scan import Watch

HELD = "https://jobs.example.org/acme-robotics/held"  # a page the scan waits on, while it runs
SEARCH = "https://www.glassdoor.fr/Search/results.htm?keyword="
PROFILE = "https://www.glassdoor.fr/Pr%C3%A9sentation/Travailler-chez-{}-EI_IE{}.11,25.htm"
CAPTCHA = "<html><body><h1>Vérifiez que vous êtes un humain</h1></body></html>"
NO_COMPANY = (
    "<html><head><title>Résultats pour « Zenith Labs » | Glassdoor</title></head><body>"
    '<div data-test="companies-module"><h2>Entreprises</h2>'
    "<p>Nous n'avons trouvé aucune entreprise correspondant à « Zenith Labs ».</p></div></body>"
)


def _cards(*companies: tuple[str, str, int]) -> str:
    """A search page: each employer a card, its name in a span, in a link to its page."""
    cards = "".join(
        f'<a href="/Pr%C3%A9sentation/Travailler-chez-{name.replace(" ", "-")}-EI_IE{n}.11,25.htm">'
        f'<div data-test="company-card"><div><span>{name}</span><span>Informatique</span></div>'
        f"<div><span>{rating}★</span><span>avis</span></div></div></a>"
        for name, rating, n in companies
    )
    return (
        '<html><body><div data-test="companies-module"><h2>Entreprises</h2>'
        f"{cards}</div></body></html>"
    )


SEARCH_PAGE = _cards(("Acme Robotics", "3,9", 100), ("Acme Bakery", "2,0", 200))
# Glassdoor's markup since December 2026: the link is inside the card, the logo before the name.
TODAY_PAGE = (
    '<html><body><div data-test="companies-module"><div data-test="company-card">'
    '<a href="/Présentation/Travailler-chez-Acme-Robotics-EI_IE100.11,25.htm">'
    '<div aria-label="Acme Robotics logo"><div><img src="/logo.png" alt="avatar"></div></div>'
    "<div><div><span>Acme Robotics</span><span>3,9<span>★</span></span></div>"
    "<div>Informatique</div></div></a></div></div></body></html>"
)
MEDIA = "https://media.glassdoor.com/sqls/100/acme-robotics-squarelogo-1700000000000.png"
LOGO_PAGE = TODAY_PAGE.replace('src="/logo.png"', f'src="{MEDIA}"')
PNG = b"\x89PNG\r\n\x1a\nAcme Robotics"
TODAY_PROFILE = (
    "https://www.glassdoor.fr/Présentation/Travailler-chez-Acme-Robotics-EI_IE100.11,25.htm"
)


class Network:
    """Every offer page answers PAGE; HELD waits for release."""

    def __init__(self) -> None:
        self.reached, self.release = threading.Event(), threading.Event()

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == HELD:
            self.reached.set()
            assert self.release.wait(10)
            return httpx2.Response(500)  # the offer stays new for the next scan
        return httpx2.Response(200, text=PAGE, headers={"Content-Type": "text/html"})


@pytest.fixture
def network() -> Network:
    return Network()


@pytest.fixture
def now() -> list[datetime]:
    return [NOON]


@pytest.fixture
def data_dir(candidate_dir: Path) -> Path:
    return candidate_dir


@pytest.fixture
def app(data_dir: Path, network: Network, now: list[datetime]) -> FastAPI:
    usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
    runner = AgentRunner(FakeBackend([AgentResult(output=CARD, usage=usage)] * 5))
    http = httpx2.Client(transport=httpx2.MockTransport(network))
    watch = Watch(http=http, runner=runner, ms_client_id=None)
    return create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: now[0])


def _offer(
    data_dir: Path, company: str, slug: str, state: str = "triaged", contract: str | None = None
) -> int:
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/{slug}", title="Data engineer",
                      company=company, state=state, contract=contract)  # fmt: skip
        session.add(offer)
        session.flush()
        if state == "triaged":
            run = AgentRun(
                user_id=1, offer_id=offer.id, agent="triage", model=TRIAGE_MODEL,
                started_at=datetime(2026, 11, 20, 9, 0), duration_ms=1, outcome="ok",
            )  # fmt: skip
            session.add(run)
            session.flush()
            card: dict[str, Any] = {
                key: CARD[key] for key in ("tags", "about", "mission", "pros", "cons")
            }
            session.add(Triage(user_id=1, offer_id=offer.id, agent_run_id=run.id, score=80, **card))
        offer_id = offer.id
    engine.dispose()
    return offer_id


def _held(data_dir: Path) -> None:
    """The offer the startup scan waits on, so that a scan is running."""
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        session.add(Offer(user_id=1, url=HELD, title="Data engineer", company="Held Company"))
    engine.dispose()


def _rows(data_dir: Path) -> list[CompanyRating]:
    engine = open_database(data_dir)
    with Session(engine) as session:
        rows = list(session.scalars(select(CompanyRating).order_by(CompanyRating.id)))
    engine.dispose()
    return rows


def _scan_errors(client: TestClient) -> list[str]:
    return client.get("/api/scan").json()["last_scan"]["errors"]


def _ask(client: TestClient) -> dict[str, str | None]:
    return client.get("/api/browser/glassdoor", headers=EXTENSION).json()


def _read(client: TestClient, company: str | None, html: str) -> dict[str, str | None]:
    answer = client.post("/api/browser/glassdoor", json={"company": company, "html": html},
                         headers=EXTENSION)  # fmt: skip
    assert answer.status_code == 200, answer.text
    return answer.json()


def _companies(client: TestClient, html: str = NO_COMPANY, until: int = 100) -> list[str]:
    """Read every company the scan asks for, each with html; their names, in the order asked."""
    names: list[str] = []
    while len(names) < until and (asked := _ask(client))["company"]:
        names.append(str(asked["company"]))
        _read(client, asked["company"], html)
    return names


@pytest.fixture
def running(app: FastAPI, data_dir: Path, network: Network) -> Iterator[TestClient]:
    """A client of the app with the startup scan running, held on an offer's page."""
    _held(data_dir)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert network.reached.wait(10)
        yield client
        network.release.set()
        app.state.scanner.wait()


def _next_scan(app: FastAPI, client: TestClient, network: Network, now: list[datetime]) -> None:
    """End the running scan, then start another one a day later, held again."""
    network.release.set()
    app.state.scanner.wait()
    now[0] += timedelta(days=1)
    network.reached.clear()
    network.release.clear()
    assert client.post("/api/scan").status_code == 202
    assert network.reached.wait(10)


def _review(client: TestClient) -> dict[str, Any]:
    return {card["company"]: card["glassdoor"] for card in client.get(
        "/api/review", params={"view": "to_review"}).json()}  # fmt: skip


def test_the_first_card_whose_name_matches_gives_the_rating_and_the_page(
    running: TestClient, data_dir: Path
):
    _offer(data_dir, "Acme Robotics", "robots-1")
    _offer(data_dir, "ACME Robotics SAS", "robots-2")

    asked = _ask(running)
    assert asked["url"] == f"{SEARCH}{asked['company'].replace(' ', '+')}"  # type: ignore[union-attr]
    _read(running, asked["company"], SEARCH_PAGE)

    [row] = _rows(data_dir)
    assert (row.rating, row.url) == (3.9, PROFILE.format("Acme-Robotics", 100))
    expected = {"rating": 3.9, "url": PROFILE.format("Acme-Robotics", 100)}
    assert _review(running) == {"Acme Robotics": expected, "ACME Robotics SAS": expected}


def test_a_card_holding_its_link_gives_the_rating_and_the_page(running: TestClient, data_dir: Path):
    _offer(data_dir, "Acme Robotics", "robots-1")

    _read(running, _ask(running)["company"], TODAY_PAGE)

    url = "https://www.glassdoor.fr/Présentation/Travailler-chez-Acme-Robotics-EI_IE100.11,25.htm"
    assert _review(running) == {"Acme Robotics": {"rating": 3.9, "url": url}}


def test_a_card_named_by_the_first_words_of_the_company_gives_its_rating_the_longest_first(
    running: TestClient, data_dir: Path
):
    _offer(data_dir, "Acme Robotics Systems France", "robots-1")
    page = _cards(("Acme", "2,0", 200), ("Acme Robotics", "3,9", 100), ("Robotics", "1,0", 300))

    _read(running, _ask(running)["company"], page)

    expected = {"rating": 3.9, "url": PROFILE.format("Acme-Robotics", 100)}
    assert _review(running) == {"Acme Robotics Systems France": expected}


def test_a_company_with_no_matching_card_has_no_rating_and_no_error_until_30_days_pass(
    app: FastAPI, running: TestClient, network: Network, now: list[datetime], data_dir: Path
):
    _offer(data_dir, "Zenith Labs", "zenith-1")

    assert _companies(running, SEARCH_PAGE) == ["Zenith Labs", "Held Company"]

    [zenith, _] = _rows(data_dir)
    assert (zenith.rating, zenith.url) == (None, None)
    assert _scan_errors(running) == []
    assert _review(running) == {"Zenith Labs": None}
    now[0] += timedelta(days=29)
    assert _ask(running)["company"] is None
    now[0] += timedelta(days=2)
    assert _ask(running)["company"] == "Zenith Labs"


def test_a_company_is_read_once_for_its_offers_and_again_only_after_30_days(
    app: FastAPI, running: TestClient, network: Network, now: list[datetime], data_dir: Path
):
    _offer(data_dir, "Acme Robotics", "robots-1")
    _offer(data_dir, "ACME Robotics SAS", "robots-2")
    _offer(data_dir, "Acme Robotics", "robots-3", state="described")

    assert sorted(_companies(running, SEARCH_PAGE)) == ["Acme Robotics", "Held Company"]

    assert len(_rows(data_dir)) == 2
    now[0] += timedelta(days=29)
    assert _ask(running)["company"] is None
    now[0] += timedelta(days=2)
    assert _ask(running)["company"] in {"Acme Robotics", "ACME Robotics SAS"}


def test_an_offer_set_aside_or_decided_asks_for_no_rating(running: TestClient, data_dir: Path):
    _offer(data_dir, "Brume", "brume", state="new", contract="Stage")  # screening sets it aside
    _offer(data_dir, "Cèdre", "cedre", state="screened_out")
    for state in ("accepted", "declined", "later"):
        _offer(data_dir, f"Dune {state}", f"dune-{state}", state=state)

    assert _companies(running) == ["Held Company"]


def test_a_new_offer_that_screening_lets_through_is_asked_for(running: TestClient, data_dir: Path):
    _offer(data_dir, "Écorce", "ecorce", state="new")

    assert sorted(_companies(running)) == ["Held Company", "Écorce"]


def test_a_decided_offer_shows_a_rating_already_stored(running: TestClient, data_dir: Path):
    _offer(data_dir, "Acme Robotics", "robots-1")
    _read(running, "Acme Robotics", SEARCH_PAGE)
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        session.add(Offer(user_id=1, url="https://jobs.example.org/robots-2", title="Data analyst",
                          company="Acme Robotics SAS", state="later"))  # fmt: skip
    engine.dispose()

    cards = running.get("/api/review", params={"view": "later"}).json()

    assert [card["glassdoor"]["rating"] for card in cards] == [3.9]


@pytest.mark.parametrize("html", [CAPTCHA, "<html><body>Error 503</body></html>", ""])
def test_a_page_that_is_not_the_results_is_recorded_stops_the_scan_and_is_asked_again_in_a_day(
    app: FastAPI,
    running: TestClient,
    network: Network,
    now: list[datetime],
    data_dir: Path,
    html: str,
):
    _offer(data_dir, "Acme Robotics", "robots-1")
    _offer(data_dir, "Brume", "brume")
    asked = _ask(running)

    answer = _read(running, asked["company"], html)

    assert answer == {"company": None, "url": None, "logo": None}  # the scan reads nothing more
    assert _ask(running) == {"company": None, "url": None}
    [row] = _rows(data_dir)
    assert (row.rating, row.url, row.company) == (None, None, asked["company"])
    assert "glassdoor_unreadable" in _scan_errors(running)
    assert _review(running)[asked["company"]] is None  # type: ignore[index]

    _next_scan(app, running, network, now)  # a day later
    assert asked["company"] in _companies(running, SEARCH_PAGE)
    assert len(_rows(data_dir)) == 3  # asked again: the same row, no second one


def test_a_tab_that_did_not_load_is_recorded_like_an_unreadable_page(
    running: TestClient, data_dir: Path
):
    _offer(data_dir, "Acme Robotics", "robots-1")
    asked = _ask(running)

    failed = running.post("/api/browser/glassdoor", json={"company": asked["company"]},
                          headers=EXTENSION)  # fmt: skip

    assert failed.json() == {"company": None, "url": None, "logo": None}
    assert "glassdoor_unreadable" in _scan_errors(running)
    [row] = _rows(data_dir)
    assert (row.rating, row.company) == (None, asked["company"])


def test_a_rating_already_stored_survives_a_page_that_cannot_be_read(
    app: FastAPI, running: TestClient, network: Network, now: list[datetime], data_dir: Path
):
    _offer(data_dir, "Acme Robotics", "robots-1")
    _read(running, "Acme Robotics", SEARCH_PAGE)
    now[0] += timedelta(days=31)

    _read(running, "Acme Robotics", CAPTCHA)

    assert _review(running)["Acme Robotics"]["rating"] == 3.9  # type: ignore[index]


def test_at_most_20_companies_are_read_per_scan(
    app: FastAPI, running: TestClient, network: Network, now: list[datetime], data_dir: Path
):
    for n in range(24):
        _offer(data_dir, f"Société {n:02d}", f"societe-{n}")

    first = _companies(running)
    assert len(first) == 20
    assert _ask(running)["company"] is None

    _next_scan(app, running, network, now)
    second = _companies(running)
    assert len(second) == 5  # the 4 left, and the held offer's company
    assert not set(first) & set(second)


def test_a_search_page_gives_its_cards_and_the_results_header():
    page = read_search(SEARCH_PAGE)

    assert page.readable
    assert [(e.name, e.rating) for e in page.employers] == [
        ("Acme Robotics", 3.9), ("Acme Bakery", 2.0)
    ]  # fmt: skip
    assert read_search(NO_COMPANY).readable and read_search(NO_COMPANY).employers == []
    assert not read_search(CAPTCHA).readable


def test_nothing_is_asked_while_no_scan_runs(app: FastAPI, data_dir: Path):
    _offer(data_dir, "Acme Robotics", "robots-1")
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        at = NOON.astimezone(UTC).replace(tzinfo=None)
        session.add(Scan(user_id=1, by_hand=False, started_at=at, finished_at=at, errors=[]))
    engine.dispose()

    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert _ask(client) == {"company": None, "url": None}


def _logo(client: TestClient, company: str, content: bytes = PNG, kind: str = "image/png") -> int:
    """Post the bytes of a logo applAI named, as the extension fetched them; the status."""
    data = base64.b64encode(content).decode()
    answer = client.post("/api/browser/glassdoor/logo", headers=EXTENSION,
                         json={"company": company, "type": kind, "data": data})  # fmt: skip
    return answer.status_code


def _logos(client: TestClient) -> dict[str, str | None]:
    return {card["company"]: card["logo"] for card in client.get(
        "/api/review", params={"view": "to_review"}).json()}  # fmt: skip


def test_a_company_with_no_logo_gets_its_matching_cards_logo_and_its_offers_show_it(
    running: TestClient, data_dir: Path
):
    _offer(data_dir, "Acme Robotics", "robots-1")

    answer = _read(running, _ask(running)["company"], LOGO_PAGE)

    assert answer["logo"] == {"company": "Acme Robotics", "url": MEDIA}
    assert _logo(running, "Acme Robotics") == 204
    assert (data_dir / "logos" / "acme-robotics.png").read_bytes() == PNG
    assert _logos(running) == {"Acme Robotics": "acme-robotics.png"}


def test_a_search_with_no_matching_card_or_a_logo_off_glassdoors_media_asks_for_none(
    running: TestClient, data_dir: Path
):
    _offer(data_dir, "Zenith Labs", "zenith-1")
    _offer(data_dir, "Acme Robotics", "robots-1")

    assert _read(running, "Zenith Labs", LOGO_PAGE)["logo"] is None
    assert _read(running, "Acme Robotics", TODAY_PAGE)["logo"] is None  # its img is /logo.png


def test_a_company_that_has_a_logo_keeps_it_and_no_image_is_asked_for(
    running: TestClient, data_dir: Path
):
    _offer(data_dir, "Acme Robotics", "robots-1")
    logos = data_dir / "logos"
    logos.mkdir()
    (logos / "acme-robotics.jpg").write_bytes(b"the offer's own logo")

    assert _read(running, "Acme Robotics", LOGO_PAGE)["logo"] is None
    assert _logo(running, "Acme Robotics") == 204  # posted anyway: nothing to do

    assert [file.name for file in logos.iterdir()] == ["acme-robotics.jpg"]
    assert (logos / "acme-robotics.jpg").read_bytes() == b"the offer's own logo"
    assert _logos(running) == {"Acme Robotics": "acme-robotics.jpg"}


@pytest.mark.parametrize(
    ("kind", "content"),
    [
        ("text/html", b"<html>Forbidden</html>"),  # not an image
        ("image/svg+xml", b"<svg></svg>"),  # it can hold scripts
        ("image/png", b""),
        ("image/png", b"\x89PNG" + b"0" * 1_000_000),  # too big
    ],
)
def test_an_image_that_fails_records_nothing_the_rating_is_kept_and_a_retry_is_kept(
    running: TestClient, data_dir: Path, kind: str, content: bytes
):
    _offer(data_dir, "Acme Robotics", "robots-1")
    _read(running, "Acme Robotics", LOGO_PAGE)

    assert _logo(running, "Acme Robotics", content, kind) == 422

    assert not (data_dir / "logos").exists() or not list((data_dir / "logos").iterdir())
    assert _review(running) == {"Acme Robotics": {"rating": 3.9, "url": TODAY_PROFILE}}
    assert _logos(running) == {"Acme Robotics": None}
    assert _logo(running, "Acme Robotics") == 204  # the next try is kept
    assert _logos(running) == {"Acme Robotics": "acme-robotics.png"}


def test_data_that_is_not_base64_records_nothing(running: TestClient, data_dir: Path):
    sent = {"company": "Acme Robotics", "type": "image/png", "data": "%%%"}

    answer = running.post("/api/browser/glassdoor/logo", headers=EXTENSION, json=sent)

    assert answer.status_code == 422
    assert not (data_dir / "logos").exists()


def test_two_logos_posted_at_once_for_a_company_keep_one_never_both(
    running: TestClient, data_dir: Path
):
    _offer(data_dir, "Acme Robotics", "robots-1")
    start = threading.Barrier(2)
    posted: list[int] = []

    def post(kind: str) -> None:
        start.wait()
        posted.append(_logo(running, "Acme Robotics", PNG, kind))

    threads = [threading.Thread(target=post, args=(kind,)) for kind in ("image/png", "image/jpeg")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert posted == [204, 204]
    [kept] = list((data_dir / "logos").iterdir())
    assert kept.read_bytes() == PNG
    assert _logos(running) == {"Acme Robotics": kept.name}


def _by_hand(client: TestClient, company: str) -> None:
    """Add an offer by hand, its text pasted: accepted at once, it waits for no decision."""
    pasted = {"title": "Data engineer", "company": company, "text": "Une offre, sans adresse."}
    url = f"https://www.linkedin.com/jobs/view/{company.replace(' ', '-').lower()}"
    answer = client.post("/api/by-hand", json={"url": url, **pasted})
    assert answer.status_code == 201, answer.text


def test_a_by_hand_offer_with_no_logo_gets_its_companys_card_and_is_asked_for_once(
    running: TestClient, data_dir: Path
):
    _by_hand(running, "Acme Robotics")

    assert _ask(running)["company"] == "Acme Robotics"
    assert _read(running, "Acme Robotics", LOGO_PAGE)["logo"] is not None
    assert _companies(running) == ["Held Company"]  # read already, its logo not posted yet
    assert _logo(running, "Acme Robotics") == 204

    [row] = running.get("/api/applications").json()["in_progress"]
    assert (row["company"], row["logo"]) == ("Acme Robotics", "acme-robotics.png")


def test_a_by_hand_offer_whose_company_has_a_logo_asks_for_nothing(
    running: TestClient, data_dir: Path
):
    (data_dir / "logos").mkdir()
    (data_dir / "logos" / "acme-robotics.jpg").write_bytes(b"the company's logo")
    _by_hand(running, "Acme Robotics")

    assert _companies(running) == ["Held Company"]


def test_a_company_with_two_names_shows_the_first_rating_kept_for_either(data_dir: Path):
    # Several pairs: which name of a set comes first changes from one process to the next.
    now = datetime(2026, 11, 20, 9, 0)
    pairs = [(f"norvane {n}", f"brightlake {n}") for n in "abcdefgh"]
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        for first, second in pairs:
            for name, rating in ((first, 3.9), (second, 2.0)):
                page = PROFILE.format(name, 1)
                session.add(CompanyRating(user_id=1, company=name, names=[name], rating=rating,
                                          url=page, read_at=now, due_at=now))  # fmt: skip
                session.flush()
        companies = [f"{second} ({first})" for first, second in pairs]
        found = ratings(session, 1, companies)
    engine.dispose()

    assert [found[company].rating for company in companies] == [3.9] * len(pairs)
