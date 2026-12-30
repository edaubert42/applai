"""eFinancialCareers' offers, from the searches the extension reads during a scan: the real app,
the real database; only the pages the site would serve are fixtures."""

import threading
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import httpx2
import pytest
import yaml
from demo_profile import profile_without_cv_sources
from extension_pages import EXTENSION, EXTENSION_ID, NOON, PAGE
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.database import open_database
from applai.models import Offer
from applai.profile import ProfileError, load_profile
from applai.watch.page.efinancialcareers import queries
from applai.watch.scan import Watch

HELD = "https://jobs.example.org/houle-data/held"  # a page the scan waits on, while it runs
SITE = "https://www.efinancialcareers.fr"
PERIOD = "?filters.postedDate=SEVEN&pageSize=100"
IA = f"{SITE}/jobs/IA/in-Saint-%C3%89tienne{PERIOD}"
AI_ENGINEER = f"{SITE}/jobs/AI%20Engineer/in-Saint-%C3%89tienne{PERIOD}"
SEARCH = "/api/browser/ats-search"
GOOGLE = "https://www.google.com/search?"
FIRST = f"{SITE}/emploi-France-Lyon-Ingenieur_IA.id25000001"
SECOND = f"{SITE}/emploi-France-Lyon-AI_Engineer__Finance.id25000002"
KNOWN = f"{SITE}/emploi-France-Lyon-Data_Engineer.id25000003"
CAPTCHA = "<html><body><h1>Human Verification</h1><div id='captcha-container'></div></body></html>"
GOOGLE_CAPTCHA = "<html><body><form id='captcha-form'></form></body></html>"


def _card(href: str, title: str, company: str, spans: str, kind: str = "job-search") -> str:
    """One card as the site lays it out: a result, or one of its « most viewed » offers."""
    return (
        f'<efc-job-card><div class="component-card component-card-{kind}"><div class="title">'
        f'<a class="font-subtitle-3-medium job-title" href="{href}" title="{title} - Lyon">'
        f'<h3 class="ellipsis-2-row">{title}</h3></a></div>'
        f'<div class="font-body-3 company col"> {company} </div>'
        f'<div class="font-helper-text location col">{spans}</div>'
        '<div class="info-container"><span class="dot-divider-after">Hybride</span>'
        '<span class="font-helper-text dot-divider"> il y a 5 heures </span></div>'
        "</div></efc-job-card>"
    )


def _spans(*texts: str) -> str:
    return "".join(f'<span class="dot-divider">{text}</span>' for text in texts)


MOST_VIEWED = _card(
    f"{SITE}/emploi-France-Lyon-Trader.id25000009",
    "Trader",
    "Ferrolis",
    _spans("Lyon, France"),
    kind="most-viewed",
)
RESULTS = (
    "<html><body><style>.company { color: red }</style>"
    + _card(
        f"{FIRST}?utm_source=x",
        "Ingénieur IA &amp; agents (H/F)",
        "Banque Pivoine",
        _spans("Lyon, France", "CDI", "Temps plein"),
    )
    + _card(
        SECOND.removeprefix(SITE),
        "AI <!----><span>Engineer</span> - Finance",
        "Nor<b>vane</b>",
        _spans("Lyon, France"),
    )
    # what stands after a result is no part of it
    + f'<a class="job-title" href="{SITE}/x.id1"><h3>Alertes</h3></a><div class="company">Pub</div>'
    + '<div class="location"><span>Nantes</span><span>CDD</span></div>'
    + _card(f"{KNOWN}?utm_source=x", "Data engineer", "Cèdre", _spans("Lyon, France", "CDI"))
    + _card(f"{SITE}/entreprise/ferrolis", "Ferrolis recrute", "Ferrolis", _spans("Lyon"))
    + MOST_VIEWED
    + "</body></html>"
)
FOUND = [
    (FIRST, "Ingénieur IA & agents (H/F)", "Banque Pivoine", "Lyon, France", "CDI"),
    (SECOND, "AI Engineer - Finance", "Norvane", "Lyon, France", None),
]
EMPTY = (
    "<html><body><h2> Aucune offre ne correspond à la recherche\N{NO-BREAK SPACE}effectuée. "
    f"</h2>{MOST_VIEWED}</body></html>"
)
UNKNOWN_LAYOUT = (  # the site's script holds the sentence of an empty list
    f'<div class="component-card-job-search"><a href="{FIRST}">Ingénieur IA</a></div>'
    '<script>{"none": "Aucune offre ne correspond à la recherche effectuée."}</script>'
)


def _write_profile(directory: Path, searches: list[str], places: list[str]) -> None:
    profile = yaml.safe_load(profile_without_cv_sources())
    profile["targets"]["efinancialcareers_searches"] = searches
    profile["targets"]["search_places"] = places
    (directory / "profile.yaml").write_text(yaml.safe_dump(profile, allow_unicode=True))


@pytest.fixture
def now() -> list[datetime]:
    return [NOON]


@pytest.fixture
def held() -> tuple[threading.Event, threading.Event]:
    """Set when the scan reaches HELD, and what lets it go on."""
    return threading.Event(), threading.Event()


@pytest.fixture
def app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    held: tuple[threading.Event, threading.Event],
    now: list[datetime],
) -> FastAPI:
    _write_profile(tmp_path, ["IA", "AI Engineer"], ["Saint-Étienne", "Lyon"])
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    monkeypatch.delenv("APPLAI_MS_CLIENT_ID", raising=False)
    reached, release = held

    def answer(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == HELD  # applAI asks eFinancialCareers for nothing itself
        reached.set()
        assert release.wait(10)
        return httpx2.Response(500)  # the offer stays new for the next scan

    http = httpx2.Client(transport=httpx2.MockTransport(answer))
    watch = Watch(http=http, runner=AgentRunner(FakeBackend([])), ms_client_id=None)
    return create_app(tmp_path, frontend_dir=tmp_path / "none", watch=watch, clock=lambda: now[0])


@pytest.fixture
def running(
    app: FastAPI, tmp_path: Path, held: tuple[threading.Event, threading.Event]
) -> Iterator[TestClient]:
    """A client of the app with the startup scan running, held on an offer's page."""
    engine = open_database(tmp_path)
    with Session(engine) as session, session.begin():
        session.add(Offer(user_id=1, url=HELD, title="Data engineer", company="Houle Data"))
        session.add(
            Offer(user_id=1, url=KNOWN, title="Data engineer", company="Cèdre", state="triaged")
        )
    engine.dispose()
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert held[0].wait(10)
        yield client
        held[1].set()
        app.state.scanner.wait()


def _next_scan(
    app: FastAPI,
    client: TestClient,
    held: tuple[threading.Event, threading.Event],
    now: list[datetime],
    hours: int,
) -> None:
    """End the running scan, then start another one hours later, held again."""
    reached, release = held
    release.set()
    app.state.scanner.wait()
    now[0] += timedelta(hours=hours)
    reached.clear()
    release.clear()
    assert client.post("/api/scan").status_code == 202
    assert reached.wait(10)


def _ask(client: TestClient) -> dict[str, str | None]:
    return client.get(SEARCH, headers=EXTENSION).json()


def _post(client: TestClient, query: str | None, html: str | None) -> dict[str, str | None]:
    answer = client.post(SEARCH, json={"query": query, "html": html}, headers=EXTENSION)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _found(directory: Path) -> list[tuple[str, str, str, str | None, str | None]]:
    engine = open_database(directory)
    with Session(engine) as session:
        offers = session.scalars(
            select(Offer).where(Offer.source == "search_efinancialcareers").order_by(Offer.id)
        )
        found = [(o.url, o.title, o.company, o.location, o.contract) for o in offers]
    engine.dispose()
    return found


def _errors(client: TestClient) -> list[str]:
    return client.get("/api/scan").json()["last_scan"]["errors"]


def test_the_searches_are_the_profiles_around_its_first_place_and_no_agent_receives_them(
    tmp_path: Path,
):
    _write_profile(tmp_path, ["IA", "AI Engineer", "IA"], ["Saint-Étienne", "Lyon"])
    profile = load_profile(tmp_path)
    assert queries(profile) == [IA, AI_ENGINEER]
    assert "efinancialcareers_searches" not in profile.targets.model_dump()

    _write_profile(tmp_path, ["Python / C#?"], ["Lyon"])
    assert queries(load_profile(tmp_path)) == [
        f"{SITE}/jobs/Python%20%2F%20C%23%3F/in-Lyon{PERIOD}"
    ]

    for searches, places in ([], ["Lyon"]), (["IA"], []):
        _write_profile(tmp_path, searches, places)
        assert queries(load_profile(tmp_path)) == []

    _write_profile(tmp_path, [" "], ["Lyon"])  # it would find every offer
    with pytest.raises(ProfileError, match=r"targets\.efinancialcareers_searches"):
        load_profile(tmp_path)


def test_a_results_page_adds_each_result_once_and_none_of_the_most_viewed_offers(
    running: TestClient, tmp_path: Path
):
    assert _ask(running) == {"query": IA, "url": IA}  # before the Google searches

    assert _post(running, IA, RESULTS) == {"query": AI_ENGINEER, "url": AI_ENGINEER}
    after = _post(running, AI_ENGINEER, RESULTS)  # the same offers, found by another search

    assert _found(tmp_path) == FOUND
    assert str(after["url"]).startswith(GOOGLE)
    assert _errors(running) == []
    pages = running.get("/api/browser/pages", headers=EXTENSION).json()  # Chrome reads them
    assert {FIRST, SECOND} <= {page["url"] for page in pages}


def test_an_offers_page_sent_by_chrome_describes_it_without_the_sites_image_as_its_logo(
    running: TestClient, tmp_path: Path
):
    _post(running, IA, RESULTS)
    pages = running.get("/api/browser/pages", headers=EXTENSION).json()
    [offer_id] = [page["offer_id"] for page in pages if page["url"] == FIRST]
    html = f'<meta property="og:image" content="{SITE}/share.png">{PAGE}'

    sent = running.post(f"/api/browser/pages/{offer_id}", json={"html": html}, headers=EXTENSION)

    assert sent.status_code == 204
    engine = open_database(tmp_path)
    with Session(engine) as session:
        offer = session.get_one(Offer, offer_id)
        assert "réseaux de chaleur" in (offer.description or "")
        assert offer.logo is None
    engine.dispose()


def test_an_empty_list_is_no_error_and_a_search_is_read_once_a_day(
    app: FastAPI,
    running: TestClient,
    held: tuple[threading.Event, threading.Event],
    now: list[datetime],
    tmp_path: Path,
):
    _post(running, IA, EMPTY)
    _post(running, AI_ENGINEER, EMPTY)
    assert _found(tmp_path) == []
    assert _errors(running) == []

    _next_scan(app, running, held, now, hours=1)
    assert str(_ask(running)["url"]).startswith(GOOGLE)
    _next_scan(app, running, held, now, hours=24)
    asked = _ask(running)
    while str(asked["url"]).startswith(GOOGLE):  # never read yet: before the searches read
        asked = _post(running, asked["query"], "<div id='rso'></div>")
        if asked["url"] is None:
            _next_scan(app, running, held, now, hours=1)
            asked = _ask(running)
    assert asked == {"query": IA, "url": IA}


@pytest.mark.parametrize("html", [CAPTCHA, UNKNOWN_LAYOUT, MOST_VIEWED, "", None])
def test_a_page_not_read_is_recorded_leaves_google_its_searches_and_is_read_at_the_next_scan(
    app: FastAPI,
    running: TestClient,
    held: tuple[threading.Event, threading.Event],
    now: list[datetime],
    tmp_path: Path,
    html: str | None,
):
    after = _post(running, IA, html)

    assert str(after["url"]).startswith(GOOGLE)  # no other eFinancialCareers search
    assert _errors(running) == ["efinancialcareers_blocked"]
    assert _found(tmp_path) == []

    _next_scan(app, running, held, now, hours=1)
    assert _errors(running) == []
    assert _ask(running)["query"] == IA  # still due
    _post(running, IA, RESULTS)
    _post(running, IA, RESULTS)  # a retry with the same page
    assert _found(tmp_path) == FOUND


def test_a_google_captcha_leaves_efinancialcareers_its_searches(
    running: TestClient, tmp_path: Path
):
    google = _post(running, IA, EMPTY)["query"]
    assert google == AI_ENGINEER
    google = _post(running, AI_ENGINEER, None)["query"]  # recorded, and the Google ones go on

    assert _post(running, google, GOOGLE_CAPTCHA) == {"query": None, "url": None}
    assert _errors(running) == ["efinancialcareers_blocked", "ats_search_blocked"]


def test_two_searches_failing_at_once_are_both_recorded(running: TestClient, tmp_path: Path):
    start = threading.Barrier(2)

    def post(query: str) -> None:
        start.wait(5)
        _post(running, query, None)

    queries_ = (IA, 'site:jobs.lever.co ("Data engineer") (Lyon)')
    posts = [threading.Thread(target=post, args=(query,)) for query in queries_]
    for thread in posts:
        thread.start()
    for thread in posts:
        thread.join(30)

    assert sorted(_errors(running)) == ["ats_search_blocked", "efinancialcareers_blocked"]
    assert _ask(running) == {"query": None, "url": None}
