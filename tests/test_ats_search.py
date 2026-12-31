"""Offers posted only on an ATS, found through Google site: searches the extension reads during a
scan: the real app, the real database; only the pages Google would serve are fixtures."""

import re
import threading
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
import yaml
from demo_profile import profile_without_cv_sources
from extension_pages import CARD, EXTENSION, EXTENSION_ID, NOON, PAGE
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import AtsSearch, Offer
from applai.offers.triage import TRIAGE_MODEL
from applai.profile import ProfileError, load_profile
from applai.watch.ats import is_ats_host
from applai.watch.ats_search import HOSTS, queries
from applai.watch.scan import Watch

HELD = "https://jobs.example.org/houle-data/held"  # a page the scan waits on, while it runs
GOOGLE = "https://www.google.com/search?hl=fr&q="
ROLES = ["Data engineer", "Analytics engineer", "Machine learning engineer",
         "Data platform engineer", "Business intelligence developer", "Data quality engineer",
         "Big data software engineer"]  # fmt: skip
PLACES = ["Lyon", "Villeurbanne", "Saint-Étienne"]
LEVER = "https://jobs.lever.co/brindille-studio/0b9e2c6a-1f7d-4a5e-9c3b-2d8e7f6a5b4c"
ASHBY = "https://jobs.ashbyhq.com/norvane/3f2a9b1c-5d4e-4f6a-8b7c-1e2d3c4b5a69"
GREENHOUSE = "https://job-boards.greenhouse.io/pivoine/jobs/4012345007"
WORKABLE = "https://apply.workable.com/givre-energie/j/A1B2C3D4E5"
TEAMTAILOR = "https://ardoise.teamtailor.com/jobs/5123456-data-engineer"
SMARTRECRUITERS = "https://jobs.smartrecruiters.com/Ferrolis/744000012345678-data-engineer"
KNOWN_URL = "https://jobs.lever.co/cedre/7c6b5a49-3e2d-4c1b-a0f9-8e7d6c5b4a32"
KNOWN_TITLE = "https://jobs.ashbyhq.com/dune/9a8b7c6d-5e4f-4a3b-9c2d-1e0f9a8b7c6d"
CAPTCHA = (
    "<html><body><form id='captcha-form'><p>Nos systèmes ont détecté un trafic exceptionnel "
    "sur votre réseau informatique.</p></form></body></html>"
)
CONSENT = (
    "<html><body><h1>Avant d\N{RIGHT SINGLE QUOTATION MARK}accéder à Google</h1>"
    "<button>Tout accepter</button></body></html>"
)
NO_LIST = "<html><body><p>Une erreur est survenue.</p></body></html>"


def _result(href: str, title: str) -> str:
    """One organic result as Google lays it out: a link holding the page's title in an h3."""
    return (
        f'<div class="g"><div><a jsname="UWckNb" href="{href}"><br><h3 class="LC20lb">'
        f"{title}</h3><div><cite>{urlsplit(href).hostname}</cite></div></a></div>"
        "<div><span>Lyon · CDI · Rejoignez une équipe de 12 personnes.</span></div></div>"
    )


def _results(*results: tuple[str, str], extra: str = "") -> str:
    found = "".join(_result(href, title) for href, title in results)
    return (f'<html><body><div id="search"><div id="rso">{found}{extra}</div></div>'
            "</body></html>")  # fmt: skip


EMPTY = _results()
PAGE_OF_RESULTS = _results(
    (LEVER, "Brindille - Data engineer"),
    (f"{ASHBY}/application", "Analytics engineer @ Norvane"),
    (GREENHOUSE, "Job Application for Data platform engineer at Pivoine Analytics"),
    (f"{WORKABLE}/", "Data engineer - Givre Énergie"),
    (TEAMTAILOR, "Data engineer"),
    (f"/url?q={SMARTRECRUITERS}&sa=U", "Data engineer - Ferrolis"),
    ("https://jobs.lever.co/brindille-studio", "Brindille"),  # the company's list of offers
    ("https://boards.greenhouse.io/pivoine", "Jobs at Pivoine Analytics"),
    ("https://www.example.org/careers/data-engineer", "Data engineer - Example"),  # not an ATS
    (f"{KNOWN_URL}/apply", "Cèdre - Data engineer"),  # known by its URL
    (KNOWN_TITLE, "Analytics engineer @ Dune"),  # known from a LinkedIn alert
    extra=f'<a href="https://jobs.lever.co/opale/{"1" * 8}-2222-3333-4444-{"5" * 12}">Opale</a>',
)
FOUND = {
    (LEVER, "Data engineer", "Brindille"),
    (ASHBY, "Analytics engineer", "Norvane"),
    (GREENHOUSE, "Data platform engineer", "Pivoine Analytics"),
    (WORKABLE, "Data engineer", "Givre Énergie"),
    (TEAMTAILOR, "Data engineer", "Ardoise"),
    (SMARTRECRUITERS, "Data engineer", "Ferrolis"),
}


def _write_profile(directory: Path, places: list[str] | None) -> None:
    profile = yaml.safe_load(profile_without_cv_sources())
    profile["targets"]["roles"] = ROLES
    if places is None:
        profile["targets"].pop("search_places", None)
    else:
        profile["targets"]["search_places"] = places
    (directory / "profile.yaml").write_text(yaml.safe_dump(profile, allow_unicode=True))


def _words(query: str) -> int:
    """At most as many words as Google counts: hyphenated parts apart, OR and site: included."""
    return len(re.sub(r'[-"()]', " ", query).split())


def _set_targets(directory: Path, **targets: object) -> None:
    profile = yaml.safe_load((directory / "profile.yaml").read_text())
    profile["targets"].update(targets)
    (directory / "profile.yaml").write_text(yaml.safe_dump(profile, allow_unicode=True))


def _titles(built: list[str], host: str) -> list[list[str]]:
    """The titles of each search of host, in the order built."""
    mine = (q.removeprefix(f"site:{host} (") for q in built if q.startswith(f"site:{host} ("))
    return [re.findall(r'"([^"]+)"', q.split(") (")[0]) for q in mine]


class Network:
    """Every offer page answers PAGE, HTTP 500 for those in failing; HELD waits for release."""

    def __init__(self) -> None:
        self.reached, self.release = threading.Event(), threading.Event()
        self.failing: set[str] = set()

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == HELD:
            self.reached.set()
            assert self.release.wait(10)
            return httpx2.Response(500)  # the offer stays new for the next scan
        if str(request.url) in self.failing:
            return httpx2.Response(500)
        return httpx2.Response(200, text=PAGE, headers={"Content-Type": "text/html"})


@pytest.fixture
def network() -> Network:
    return Network()


@pytest.fixture
def now() -> list[datetime]:
    return [NOON]


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _write_profile(tmp_path, PLACES)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    monkeypatch.delenv("APPLAI_MS_CLIENT_ID", raising=False)
    return tmp_path


@pytest.fixture
def app(data_dir: Path, network: Network, now: list[datetime]) -> FastAPI:
    usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
    runner = AgentRunner(FakeBackend([AgentResult(output=CARD, usage=usage)] * 40))
    http = httpx2.Client(transport=httpx2.MockTransport(network))
    watch = Watch(http=http, runner=runner, ms_client_id=None)
    return create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: now[0])


@pytest.fixture
def running(app: FastAPI, data_dir: Path, network: Network) -> Iterator[TestClient]:
    """A client of the app with the startup scan running, held on an offer's page."""
    _seed(data_dir, Offer(user_id=1, url=HELD, title="Data engineer", company="Houle Data"))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert network.reached.wait(10)
        yield client
        network.release.set()
        app.state.scanner.wait()


def _seed(data_dir: Path, *offers: Offer) -> None:
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        session.add_all(offers)
    engine.dispose()


def _seed_known(data_dir: Path) -> None:
    """The offers two results of PAGE_OF_RESULTS repeat: by URL, and from a LinkedIn alert."""
    _seed(
        data_dir,
        Offer(user_id=1, url=KNOWN_URL, title="Data engineer", company="Cèdre", state="triaged"),
        Offer(user_id=1, url="https://www.linkedin.com/jobs/view/4100000002", company="DUNE",
              title="Analytics engineer (H/F)", source="alert_linkedin", state="triaged"),
    )  # fmt: skip


def _offers(data_dir: Path) -> list[Offer]:
    engine = open_database(data_dir)
    with Session(engine) as session:
        offers = list(session.scalars(select(Offer).where(Offer.url != HELD).order_by(Offer.id)))
    engine.dispose()
    return offers


def _found(data_dir: Path) -> list[tuple[str, str, str]]:
    """The offers the searches added: URL, title and company, sorted."""
    found = (o for o in _offers(data_dir) if o.source == "search_ats")
    return sorted((o.url, o.title, o.company) for o in found)


def _searches_read(data_dir: Path) -> list[str]:
    engine = open_database(data_dir)
    with Session(engine) as session:
        read = list(session.scalars(select(AtsSearch.query).order_by(AtsSearch.id)))
    engine.dispose()
    return read


def _next_scan(app: FastAPI, client: TestClient, network: Network, now: list[datetime],
               hours: int) -> None:  # fmt: skip
    """End the running scan, then start another one hours later, held again."""
    network.release.set()
    app.state.scanner.wait()
    now[0] += timedelta(hours=hours)
    network.reached.clear()
    network.release.clear()
    assert client.post("/api/scan").status_code == 202
    assert network.reached.wait(10)


def _ask(client: TestClient) -> str | None:
    """The search the extension is to read next, from its Google URL; none when none is."""
    answer = client.get("/api/browser/ats-search", headers=EXTENSION)
    assert answer.status_code == 200, answer.text
    return _query(answer.json())


def _query(answer: dict[str, str | None]) -> str | None:
    url = answer["url"]
    if url is None:
        assert answer["query"] is None
        return None
    assert url.startswith(GOOGLE)
    [query] = parse_qs(urlsplit(url).query)["q"]
    assert query == answer["query"]
    return query


def _post(client: TestClient, query: str, html: str | None) -> str | None:
    body = {"query": query} if html is None else {"query": query, "html": html}
    answer = client.post("/api/browser/ats-search", json=body, headers=EXTENSION)
    assert answer.status_code == 200, answer.text
    return _query(answer.json())


def _read_all(client: TestClient, html: str = EMPTY) -> list[str]:
    """Read every search the scan gives, each with html; the searches, in the order given."""
    read: list[str] = []
    asked = _ask(client)
    while asked is not None and len(read) < 100:
        read.append(asked)
        asked = _post(client, asked, html)
    return read


def _errors(client: TestClient) -> list[str]:
    return client.get("/api/scan").json()["last_scan"]["errors"]


def test_queries_stay_within_googles_limits_cover_every_role_once_per_host(data_dir: Path):
    profile = load_profile(data_dir)
    built = queries(profile)

    assert "search_places" not in profile.targets.model_dump()  # what the agents are sent
    assert all(is_ats_host(host) for host in HOSTS) and len(HOSTS) == 13
    assert all(_words(query) <= 32 and len(query) <= 2048 for query in built)
    places = '(Lyon OR Villeurbanne OR "Saint-Étienne")'
    for host in HOSTS:
        mine = [q for q in built if q.startswith(f"site:{host} (")]
        assert len(mine) == 2  # the roles fill one query, then the last starts another
        assert all(q.endswith(f") {places}") for q in mine)
        groups = [re.fullmatch(r"site:\S+ \((.+?)\) \(.+\)", q) for q in mine]
        roles = [r for g in groups if g for r in re.findall(r'"([^"]+)"', g[1])]
        assert roles == ROLES
    assert len(built) == 26
    assert built[0] == (
        'site:jobs.ashbyhq.com ("Data engineer" OR "Analytics engineer" OR '
        '"Machine learning engineer" OR "Data platform engineer" OR '
        f'"Business intelligence developer" OR "Data quality engineer") {places}'
    )

    _write_profile(data_dir, None)
    assert queries(load_profile(data_dir)) == []


PRODUCT = ["Product Engineer", "Product Builder"]


def test_search_groups_is_an_optional_list_of_titles_lists_never_sent_to_an_agent(data_dir: Path):
    assert load_profile(data_dir).targets.search_groups == ()

    _set_targets(data_dir, search_groups=[PRODUCT])
    targets = load_profile(data_dir).targets
    assert targets.search_groups == (tuple(PRODUCT),)
    assert "search_groups" not in targets.model_dump()

    for refused in ("[[]]", "[[' ']]", "['Product Engineer']"):
        _set_targets(data_dir, search_groups=yaml.safe_load(refused))
        with pytest.raises(ProfileError, match=r"targets\.search_groups"):
            load_profile(data_dir)


def test_each_host_gets_one_search_holding_a_groups_titles_and_no_other(data_dir: Path):
    _set_targets(data_dir, search_groups=[PRODUCT])

    built = queries(load_profile(data_dir))

    for host in HOSTS:
        [group] = [titles for titles in _titles(built, host) if set(titles) & set(PRODUCT)]
        assert group == PRODUCT
    where = '(Lyon OR Villeurbanne OR "Saint-Étienne")'
    assert f'site:jobs.lever.co ("Product Engineer" OR "Product Builder") {where}' in built


def test_a_grouped_title_is_not_searched_again_and_the_others_are_as_before(data_dir: Path):
    others = ["C# developer", "Data engineer", "Analytics engineer"]
    groups = [["Ingenieur PRODUIT", "C++ developer"], ["ingénieur produit", "data ENGINEER"]]
    _set_targets(data_dir, roles=["Ingénieur produit", *others], search_groups=groups)

    built = queries(load_profile(data_dir))

    for host in HOSTS:
        assert _titles(built, host) == [
            ["Ingenieur PRODUIT", "C++ developer"],
            ["data ENGINEER"],
            ["C# developer", "Analytics engineer"],
        ]


def test_a_group_too_long_for_one_search_is_split_and_keeps_every_title(data_dir: Path):
    long = [f"Senior product engineer number {n}" for n in range(12)]
    _set_targets(data_dir, roles=["Data engineer"], search_groups=[long])

    built = queries(load_profile(data_dir))

    assert all(_words(query) <= 32 and len(query) <= 2048 for query in built)
    for host in HOSTS:
        *split, others = _titles(built, host)
        assert len(split) > 1
        assert [title for titles in split for title in titles] == long
        assert others == ["Data engineer"]


def test_without_search_groups_the_searches_are_unchanged(data_dir: Path):
    before = queries(load_profile(data_dir))

    _set_targets(data_dir, search_groups=[])

    assert queries(load_profile(data_dir)) == before


def test_a_scan_gives_a_new_groups_searches_before_those_read_and_still_15_at_most(
    app: FastAPI, running: TestClient, network: Network, now: list[datetime], data_dir: Path
):
    _read_all(running)
    _next_scan(app, running, network, now, hours=1)
    _read_all(running)  # every search of the roles was read once
    before = queries(load_profile(data_dir))
    _set_targets(data_dir, search_groups=[PRODUCT])
    new = [q for q in queries(load_profile(data_dir)) if q not in before]
    assert len(new) == len(HOSTS)

    _next_scan(app, running, network, now, hours=24)

    assert _read_all(running) == [*new, *before[: 15 - len(new)]]
    assert _ask(running) is None


def test_a_scan_reads_15_searches_then_none_and_the_next_within_a_day_only_the_others(
    app: FastAPI, running: TestClient, network: Network, now: list[datetime], data_dir: Path
):
    built = queries(load_profile(data_dir))

    first = _read_all(running)
    assert first == built[:15]
    assert _ask(running) is None

    _next_scan(app, running, network, now, hours=1)
    second = _read_all(running)
    assert second == built[15:]  # those never read first, in order
    assert _ask(running) is None
    assert _searches_read(data_dir) == built

    _next_scan(app, running, network, now, hours=24)  # the first read are due again
    assert _read_all(running) == built[:15]


def test_a_results_page_adds_one_offer_per_ats_offer_link_with_its_title_and_company(
    running: TestClient, data_dir: Path
):
    _seed_known(data_dir)

    _post(running, str(_ask(running)), PAGE_OF_RESULTS)

    assert _found(data_dir) == sorted(FOUND)
    assert len(_offers(data_dir)) == len(FOUND) + 2
    added = [o for o in _offers(data_dir) if o.source == "search_ats"]
    read = {o.state for o in added if o.url != WORKABLE}
    assert read <= {"described", "triaged"}  # read as any new offer
    assert [o.state for o in added if o.url == WORKABLE] == ["new"]  # the extension reads it
    assert _errors(running) == []


def test_a_result_takes_its_company_from_the_urls_slug_not_from_the_headings_last_part(
    running: TestClient, data_dir: Path
):
    workday = "https://brindille.wd3.myworkdayjobs.com/en-US/Careers/job/Paris/AI-Engineer_R1"
    recruitee = "https://northwind.recruitee.com/o/ai-engineer"
    smart = "https://jobs.smartrecruiters.com/Brindille"
    lever = "https://jobs.lever.co/northwind-labs/0b9e2c6a-1f7d-4a5e-9c3b-2d8e7f6a5b4c"
    greenhouse = "https://job-boards.greenhouse.io/northwind54/jobs/4012345007"
    smart_title = f"{smart}/744000012345678-forward-deployed-engineer"
    smart_prefixed = f"{smart}/744000012345678-applied-ai-engineer"
    page = _results(
        (workday, "AI Engineer - F/H - Myworkdayjobs.com"),
        (recruitee, "AI Engineer H/F - Paris"),
        (smart_title, "Forward Deployed Engineer - Industrial AI"),
        (smart_prefixed, "Brindille Applied AI Engineer"),
        (lever, "Data Engineer - Northwind Labs"),
        (greenhouse, "Platform Engineer"),
    )

    _post(running, str(_ask(running)), page)

    assert _found(data_dir) == sorted([
        (workday, "AI Engineer - F/H", "Brindille"),
        (recruitee, "AI Engineer H/F - Paris", "Northwind"),
        (smart_title, "Forward Deployed Engineer - Industrial AI", "Brindille"),
        (smart_prefixed, "Applied AI Engineer", "Brindille"),
        (lever, "Data Engineer", "Northwind Labs"),
        (greenhouse, "Platform Engineer", "Northwind"),
    ])  # fmt: skip
    assert _errors(running) == []


def test_a_result_title_drops_the_words_the_ats_site_puts_in_its_heading(
    running: TestClient, data_dir: Path
):
    smart = "https://jobs.smartrecruiters.com/Northwind/744000012345678-{}"
    green = "https://job-boards.greenhouse.io/northwind/jobs/4012345007"
    taleez = "https://taleez.com/apply/lead-ai-engineer-paris"
    personio = "https://northwind.jobs.personio.com/job/2012345"
    teamtailor = "https://northwind.teamtailor.com/jobs/5123456-product-engineer"
    forward = smart.format("forward-deployed-engineer")
    applied = smart.format("applied-ai-engineer")
    page = _results(
        (forward, "Postuler facilement - Forward Deployed Engineer"),
        (applied, "Easy apply - Applied AI Engineer"),
        (green, "Candidature à un emploi de Data Engineer chez Northwind"),
        (taleez, "Offre d\N{RIGHT SINGLE QUOTATION MARK}emploi - Lead AI Engineer - CDI (F/H)"),
        (personio, "Forward Deployed AI Engineer (m/f/d) | Jobs at Northwind GmbH"),
        (teamtailor, "Product Engineer - Northwind careers"),
    )  # fmt: skip

    _post(running, str(_ask(running)), page)

    assert _found(data_dir) == sorted([
        (forward, "Forward Deployed Engineer", "Northwind"),
        (applied, "Applied AI Engineer", "Northwind"),
        (green, "Data Engineer", "Northwind"),
        (taleez, "Lead AI Engineer - CDI (F/H)", ""),
        (personio, "Forward Deployed AI Engineer (m/f/d)", "Northwind"),
        (teamtailor, "Product Engineer", "Northwind"),
    ])  # fmt: skip
    assert _errors(running) == []


def test_a_result_headed_with_the_sites_words_and_the_company_keeps_the_title_only(
    running: TestClient, data_dir: Path
):
    smart = "https://jobs.smartrecruiters.com/Northwind/744000012345678-{}"
    easy, french = smart.format("applied-ai-engineer"), smart.format("forward-deployed-engineer")
    page = _results(
        (easy, "Easy apply - Applied AI Engineer - Northwind"),
        (french, "Postuler facilement - Forward Deployed Engineer - Northwind"),
    )

    _post(running, str(_ask(running)), page)

    assert _found(data_dir) == sorted(
        [
            (easy, "Applied AI Engineer", "Northwind"),
            (french, "Forward Deployed Engineer", "Northwind"),
        ]
    )


def test_a_workday_result_drops_the_logo_its_heading_ends_with(running: TestClient, data_dir: Path):
    workday = "https://brindille.wd3.myworkdayjobs.com/en-US/Careers/job/Paris/AI-Engineer_R1"

    _post(running, str(_ask(running)), _results((workday, "AI Engineer - Logo")))

    assert _found(data_dir) == [(workday, "AI Engineer", "Brindille")]


def test_a_teamtailor_company_loses_career_or_careers_unless_it_is_part_of_its_name(
    running: TestClient, data_dir: Path
):
    url = "https://{}.teamtailor.com/jobs/5123456-ai-engineer"
    singular, plural, lab = (url.format(slug) for slug in ("northwind", "brindille", "career-lab"))
    page = _results(
        (singular, "AI Engineer - Northwind career"),
        (plural, "AI Engineer - Brindille careers"),
        (lab, "AI Engineer - Career Lab"),
    )

    _post(running, str(_ask(running)), page)

    assert _found(data_dir) == sorted(
        [
            (singular, "AI Engineer", "Northwind"),
            (plural, "AI Engineer", "Brindille"),
            (lab, "AI Engineer", "Career Lab"),
        ]
    )


def test_a_result_title_keeps_the_site_s_words_when_they_are_part_of_the_role(
    running: TestClient, data_dir: Path
):
    smart = "https://jobs.smartrecruiters.com/Northwind/744000012345678-product-engineer"
    green = "https://job-boards.greenhouse.io/northwind/jobs/4012345007"
    page = _results(
        (smart, "Easy Apply Product Engineer"),
        (green, "Careers Platform Engineer - Northwind"),
    )

    _post(running, str(_ask(running)), page)

    assert _found(data_dir) == sorted([
        (smart, "Easy Apply Product Engineer", "Northwind"),
        (green, "Careers Platform Engineer", "Northwind"),
    ])  # fmt: skip


def test_a_result_s_slug_loses_a_known_prefix_or_suffix_unless_it_is_only_that_word(
    running: TestClient, data_dir: Path
):
    slugs = {"northwindjobs": "Northwind", "northwindcareers": "Northwind",
             "northwindtechnology": "Northwind", "northwindlinkedin": "Northwind",
             "northwindioinc": "Northwind", "northwindhq": "Northwind",
             "teamnorthwind": "Northwind", "jobs": "Jobs"}  # fmt: skip
    url = "https://job-boards.greenhouse.io/{}/jobs/4012345007"
    titles = [*ROLES, "Data architect"]  # one each: the same title at one company is one offer
    page = _results(*zip((url.format(slug) for slug in slugs), titles, strict=True))

    _post(running, str(_ask(running)), page)

    assert _found(data_dir) == sorted(
        (url.format(slug), title, company)
        for (slug, company), title in zip(slugs.items(), titles, strict=True)
    )


@pytest.mark.parametrize("html", [CAPTCHA, CONSENT, NO_LIST, None])
def test_a_blocked_page_is_recorded_stops_the_scan_and_its_search_is_read_at_the_next(
    app: FastAPI,
    running: TestClient,
    network: Network,
    now: list[datetime],
    data_dir: Path,
    html: str | None,
):
    _seed_known(data_dir)
    asked = str(_ask(running))

    assert _post(running, asked, html) is None
    assert _ask(running) is None  # the rest of the scan reads nothing
    assert "ats_search_blocked" in _errors(running)
    assert _found(data_dir) == []
    assert _searches_read(data_dir) == []  # still due

    _next_scan(app, running, network, now, hours=1)
    assert _ask(running) == asked
    _post(running, asked, PAGE_OF_RESULTS)
    _post(running, asked, PAGE_OF_RESULTS)  # a retry with the same page
    assert _found(data_dir) == sorted(FOUND)
    assert _searches_read(data_dir) == [asked]


def test_two_overlapping_posts_of_one_page_add_each_offer_once_and_read_the_search_once(
    running: TestClient, data_dir: Path
):
    _seed_known(data_dir)
    asked = str(_ask(running))
    start = threading.Barrier(2)
    answers: list[int] = []

    def post() -> None:
        start.wait(5)
        body = {"query": asked, "html": PAGE_OF_RESULTS}
        answer = running.post("/api/browser/ats-search", json=body, headers=EXTENSION)
        answers.append(answer.status_code)

    posts = [threading.Thread(target=post) for _ in range(2)]
    for thread in posts:
        thread.start()
    for thread in posts:
        thread.join(30)

    assert answers == [200, 200]
    assert _found(data_dir) == sorted(FOUND)
    assert len(_offers(data_dir)) == len(FOUND) + 2
    assert _searches_read(data_dir) == [asked]


def test_an_offer_both_the_search_and_the_scan_failed_to_read_is_reported_once(
    app: FastAPI, data_dir: Path, network: Network
):
    # A waiting offer holds the scan before it reads the new offers, which the search adds.
    _seed(data_dir, Offer(user_id=1, url=HELD, title="Data engineer", company="Houle Data",
                          state="triaged"))  # fmt: skip
    network.failing.add(LEVER)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert network.reached.wait(10)
        _post(client, str(_ask(client)), PAGE_OF_RESULTS)  # its offers are read in the background
        network.release.set()
        app.state.scanner.wait()  # then read again by the scan, as they are still new
        errors = _errors(client)

    [lever] = [o.id for o in _offers(data_dir) if o.url == LEVER]
    assert errors.count(f"Offer {lever}: its page was not read: the page answered HTTP 500.") == 1
