import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from typing import Any

import httpx2
import pytest
from helpers import add_offer
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.models import Offer, StateChange
from applai.profile import load_profile
from applai.watch.details import (
    LOGOS_DIR,
    describe_offer,
    describe_offers,
    read_page,
    watch_client,
)

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16  # enough of a PNG for a logo
POSTING: dict[str, Any] = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Data engineer",
    "description": "<p>Pivoine Analytics aide les bibliothèques.</p><ul><li>Python</li></ul>",
    "hiringOrganization": {"@type": "Organization", "name": "Pivoine Analytics", "logo": "/logo"},
    "jobLocation": {"address": {"addressLocality": "Paris", "postalCode": "75011"}},
    "employmentType": "CDI",
    "baseSalary": {"currency": "EUR", "value": {"minValue": 48000, "maxValue": 55000}},
}


POSTING_PAGE = (
    f'<html><head><script type="application/ld+json">{json.dumps(POSTING)}</script></head>'
    "<body><p>Autre texte</p></body></html>"
)


class Site:
    """A local web server serving fictional pages, and the requests it received."""

    def __init__(self) -> None:
        self.pages: dict[str, tuple[int, str, bytes]] = {}
        self.slow: set[str] = set()
        self.requests: list[tuple[str, dict[str, str]]] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                site.requests.append((self.path, dict(self.headers.items())))
                if self.path in site.slow:
                    time.sleep(1)
                status, kind, body = site.pages.get(self.path, (404, "text/plain", b"absent"))
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def page(self, path: str, html: str) -> str:
        self.pages[path] = (200, "text/html; charset=utf-8", html.encode())
        return self.url + path

    def paths(self) -> list[str]:
        return [path for path, _ in self.requests]


@pytest.fixture
def site() -> Iterator[Site]:
    site = Site()
    site.pages["/logo"] = (200, "image/png", PNG)
    thread = threading.Thread(target=site.server.serve_forever, daemon=True)
    thread.start()
    yield site
    site.server.shutdown()
    site.server.server_close()


def _describe(engine: Engine, data_dir: Path, timeout: float = 5) -> list[str]:
    with Session(engine) as session, watch_client(timeout) as http:
        return describe_offers(session, data_dir, http).errors


def _get(engine: Engine, offer_id: int) -> Offer:
    with Session(engine) as session:
        return session.get_one(Offer, offer_id)


def test_a_posting_gives_the_offer_its_text_details_and_logo(
    engine: Engine, tmp_path: Path, site: Site
):
    offer_id = add_offer(engine, site.page("/jobs/1", POSTING_PAGE), company="")

    assert _describe(engine, tmp_path) == []

    offer = _get(engine, offer_id)
    assert offer.state == "described"
    assert offer.description == "Pivoine Analytics aide les bibliothèques.\nPython"
    assert (offer.company, offer.location, offer.contract, offer.salary, offer.detail_error) == (
        "Pivoine Analytics", "Paris 75011", "CDI", "48000-55000 EUR", None
    )  # fmt: skip
    assert (tmp_path / LOGOS_DIR / str(offer.logo)).read_bytes() == PNG
    with Session(engine) as session:
        change = session.scalars(select(StateChange).where(StateChange.offer_id == offer_id)).one()
    assert (change.from_state, change.to_state, change.actor) == ("new", "described", "watch")


def test_a_posting_with_a_street_address_gives_the_offer_its_address(
    engine: Engine, tmp_path: Path, site: Site
):
    address = {"streetAddress": "10 rue de l'Exemple", "postalCode": "75000",
               "addressLocality": "Paris"}  # fmt: skip
    posting = {**POSTING, "jobLocation": {"address": address}}
    page = f'<script type="application/ld+json">{json.dumps(posting)}</script>'
    with_street = add_offer(engine, site.page("/jobs/6", page))
    without = add_offer(engine, site.page("/jobs/7", POSTING_PAGE))

    _describe(engine, tmp_path)

    assert _get(engine, with_street).address == "10 rue de l'Exemple, 75000 Paris"
    assert _get(engine, with_street).location == "Paris 75000"
    assert _get(engine, without).address is None  # no street: no address


def test_a_page_without_a_posting_gives_its_main_text(engine: Engine, tmp_path: Path, site: Site):
    html = (
        "<html><head><title>Offre</title><style>p {color: red}</style></head><body>"
        "<nav>Accueil Offres</nav><main><h1>Data engineer</h1><p>Rejoignez Pivoine.</p>"
        "<script>track()</script></main><footer>Mentions légales</footer></body></html>"
    )
    offer_id = add_offer(engine, site.page("/jobs/2", html))

    _describe(engine, tmp_path)

    offer = _get(engine, offer_id)
    assert (offer.state, offer.description) == ("described", "Data engineer\nRejoignez Pivoine.")


@pytest.mark.parametrize(
    ("head", "logo_path"),
    [
        ('<meta property="og:image" content="/og.png">', "/og.png"),
        ('<link rel="shortcut icon" href="/icon.png">', "/icon.png"),
        ("", "/favicon.ico"),
    ],
)
def test_without_a_posting_logo_the_page_image_or_the_site_icon_is_the_logo(
    engine: Engine, tmp_path: Path, site: Site, head: str, logo_path: str
):
    site.pages[logo_path] = (200, "image/png", PNG)
    html = f"<html><head>{head}</head><body><main>Rejoignez Pivoine.</main></body></html>"
    offer_id = add_offer(engine, site.page("/jobs/3", html))

    _describe(engine, tmp_path)

    assert (tmp_path / LOGOS_DIR / str(_get(engine, offer_id).logo)).read_bytes() == PNG
    assert logo_path in site.paths()


def test_a_logo_is_downloaded_once_per_company(engine: Engine, tmp_path: Path, site: Site):
    first = add_offer(engine, site.page("/jobs/4", POSTING_PAGE))
    _describe(engine, tmp_path)
    second = add_offer(engine, site.page("/jobs/5", POSTING_PAGE))
    _describe(engine, tmp_path)

    assert _get(engine, first).logo == _get(engine, second).logo == "pivoine-analytics.png"
    assert site.paths().count("/logo") == 1
    assert [path.name for path in (tmp_path / LOGOS_DIR).iterdir()] == ["pivoine-analytics.png"]


@pytest.mark.parametrize(
    ("page", "error"),
    [
        ("missing", "the page answered HTTP 404"),
        ("slow", "the page did not answer in time"),
        ("empty", "the page has no text"),
    ],
)
def test_a_page_that_fails_records_its_error_and_leaves_the_offer_new(
    engine: Engine, tmp_path: Path, site: Site, page: str, error: str
):
    if page == "missing":
        url = site.url + "/jobs/gone"
    else:
        url = site.page(f"/jobs/{page}", "<html><body><main> </main></body></html>")
        if page == "slow":
            site.slow.add(f"/jobs/{page}")
    offer_id = add_offer(engine, url)

    errors = _describe(engine, tmp_path, timeout=0.3)

    offer = _get(engine, offer_id)
    assert (offer.state, offer.detail_error) == ("new", error)
    assert errors == [f"offer {offer_id}: {error}"]
    with Session(engine) as session:
        assert session.scalars(select(StateChange)).all() == []


def test_http_calls_send_a_generic_user_agent(engine: Engine, tmp_path: Path, site: Site):
    add_offer(engine, site.page("/jobs/6", POSTING_PAGE))

    _describe(engine, tmp_path)

    identity = load_profile(DEMO_DIR).identity
    agents = {headers["User-Agent"] for _, headers in site.requests}
    assert len(site.requests) == 2  # the page and its logo
    assert agents == {f"applAI/{version('applai')}"}
    for value in (identity.first_name, identity.last_name, identity.email):
        assert all(value.lower() not in agent.lower() for agent in agents)


def test_linkedin_offers_are_left_new_for_their_own_reader(engine: Engine, tmp_path: Path):
    offer_id = add_offer(engine, "https://www.linkedin.com/jobs/view/4000000000/")

    assert _describe(engine, tmp_path) == []

    offer = _get(engine, offer_id)
    assert (offer.state, offer.detail_error) == ("new", None)


def test_a_page_with_googles_consent_text_is_not_the_offer_and_the_offer_stays_new(
    engine: Engine, tmp_path: Path, site: Site
):
    consent = (
        "<html><body><main><h1>Avant d'accéder à Google</h1>"
        "<p>Nous utilisons des cookies pour fournir et gérer les services Google.</p>"
        "<button>Tout accepter</button></main></body></html>"
    )
    offer_id = add_offer(engine, site.page("/ml", consent))

    errors = _describe(engine, tmp_path)

    message = "Google's consent page, not the offer"
    assert errors == [f"offer {offer_id}: {message}"]
    offer = _get(engine, offer_id)
    assert (offer.state, offer.description, offer.detail_error) == ("new", None, message)


def _posting_page(**fields: Any) -> str:
    """A HelloWork-like page: POSTING without its baseSalary's amount, with fields added."""
    posting = POSTING | {"baseSalary": {"@type": "MonetaryAmount", "currency": "EUR"}} | fields
    return f'<script type="application/ld+json">{json.dumps(posting)}</script>'


@pytest.mark.parametrize(("months", "years"), [(36, 3), (18, 1)])
def test_a_posting_gives_the_years_required_and_its_estimated_salary(
    engine: Engine, tmp_path: Path, site: Site, months: int, years: int
):
    html = _posting_page(
        experienceRequirements={
            "@type": "OccupationalExperienceRequirements",
            "monthsOfExperience": months,
        },
        estimatedSalary={
            "@type": "MonetaryAmount",
            "currency": "EUR",
            "value": {"minValue": 42000, "maxValue": 46000, "unitText": "YEAR"},
        },
    )
    offer_id = add_offer(engine, site.page("/jobs/7", html))

    assert _describe(engine, tmp_path) == []

    offer = _get(engine, offer_id)
    assert (offer.years_required, offer.salary) == (years, "42000-46000 EUR per year")
    assert offer.work_mode is None  # schema.org says only whether it is remote


def test_a_telecommute_posting_gives_remote(engine: Engine, tmp_path: Path, site: Site):
    offer_id = add_offer(engine, site.page("/jobs/8", _posting_page(jobLocationType="TELECOMMUTE")))

    _describe(engine, tmp_path)

    offer = _get(engine, offer_id)
    assert (offer.work_mode, offer.years_required, offer.salary) == ("remote", None, None)


MISSIONS = "Vous construirez les pipelines de Pivoine Analytics."


def _page_with_posting(main: str) -> str:
    """A page whose JSON-LD description holds only the missions, and whose body shows main."""
    posting = POSTING | {"description": f"<p>{MISSIONS}</p>"}
    return (
        f'<html><head><script type="application/ld+json">{json.dumps(posting)}</script></head>'
        f"<body><main>{main}</main></body></html>"
    )


def test_the_page_text_holding_the_posting_description_and_more_is_the_description(
    engine: Engine, tmp_path: Path, site: Site
):
    main = (
        f"<h1>Data engineer</h1><p>{MISSIONS}</p><h2>Profil recherché</h2>"
        "<p>5 ans en Python</p><ul><li>Hybride</li><li>CDI</li></ul>"
    )
    offer_id = add_offer(engine, site.page("/jobs/9", _page_with_posting(main)))

    assert _describe(engine, tmp_path) == []

    description = _get(engine, offer_id).description or ""
    assert MISSIONS in description
    assert all(text in description for text in ("Profil recherché", "5 ans", "Hybride"))


def test_the_posting_still_gives_the_location_and_contract_when_the_page_text_is_used(
    engine: Engine, tmp_path: Path, site: Site
):
    main = f"<p>{MISSIONS}</p><h2>Profil recherché</h2><p>Contrat : stage</p><p>Lieu : Lyon</p>"
    offer_id = add_offer(engine, site.page("/jobs/10", _page_with_posting(main)), company="")

    _describe(engine, tmp_path)

    offer = _get(engine, offer_id)
    assert "Profil recherché" in (offer.description or "")
    assert (offer.location, offer.contract) == ("Paris 75011", "CDI")


def test_a_page_text_without_the_posting_description_keeps_the_posting_description(
    engine: Engine, tmp_path: Path, site: Site
):
    main = "<p>Chargement de l'offre…</p>"  # a page drawn by script
    offer_id = add_offer(engine, site.page("/jobs/11", _page_with_posting(main)))

    _describe(engine, tmp_path)

    assert _get(engine, offer_id).description == MISSIONS


_HEAD = "<html><head><title>Data engineer H/F - Pivoine Analytics</title>{}</head>"
OG_TITLE = '<meta property="og:title" content="Data engineer (CDI)">'


@pytest.mark.parametrize(
    ("html", "title"),
    [
        (_HEAD.format(OG_TITLE) + POSTING_PAGE, "Data engineer"),  # the posting's first
        (_HEAD.format(OG_TITLE) + "<body><p>Missions</p></body></html>", "Data engineer (CDI)"),
        (_HEAD.format("") + "<body><p>Missions</p></body></html>",
         "Data engineer H/F - Pivoine Analytics"),
        ("<body><p>Missions</p></body>", None),
    ],
)  # fmt: skip
def test_a_page_gives_its_title_from_the_posting_else_og_title_else_its_title_tag(
    html: str, title: str | None
):
    details = read_page(html)

    assert details.title == title
    assert "H/F" not in details.description  # the title tag is not the offer's text


def test_a_manual_offer_gets_its_title_from_the_page_while_an_alert_keeps_its_own(
    engine: Engine, tmp_path: Path, site: Site
):
    manual_posting = site.page("/jobs/manual-posting", POSTING_PAGE)
    manual_title = site.page(
        "/jobs/manual-title",
        "<html><head><title>Ingénieur données H/F</title></head>"
        "<body><main>Missions</main></body></html>",
    )
    manual_unlabeled = site.page(
        "/jobs/manual-none", "<html><body><main>Missions</main></body></html>"
    )
    alert_url = site.page("/jobs/alert", POSTING_PAGE)
    with Session(engine) as session:
        offers = [
            Offer(user_id=1, url=manual_posting, title=manual_posting, company=""),
            Offer(user_id=1, url=manual_title, title=manual_title, company=""),
            Offer(user_id=1, url=manual_unlabeled, title=manual_unlabeled, company=""),
            Offer(user_id=1, url=alert_url, title="Titre de l'alerte", company="Pivoine Analytics"),
        ]
        session.add_all(offers)
        session.commit()
        ids = [offer.id for offer in offers]

    assert _describe(engine, tmp_path) == []

    assert [_get(engine, offer_id).title for offer_id in ids] == [
        "Data engineer",
        "Ingénieur données H/F",
        manual_unlabeled,
        "Titre de l'alerte",
    ]
    assert _get(engine, ids[0]).company == "Pivoine Analytics"


ENTITY = "FR10614-ALRED NORTHWIND HEALTHCARE INTERNATIONAL SERVICES & TECHNOLOGY"
WORKDAY = "https://northwind.wd3.myworkdayjobs.com/en-US/{site}/job/Paris/Data-engineer_JR-100"


def _describe_at(engine: Engine, data_dir: Path, address: str, name: str) -> Offer:
    """An offer at address, described from a page whose hiringOrganization is name."""
    posting = {**POSTING, "hiringOrganization": {"@type": "Organization", "name": name}}
    page = f'<script type="application/ld+json">{json.dumps(posting)}</script>'
    http = httpx2.Client(transport=httpx2.MockTransport(lambda _: httpx2.Response(404)))
    with Session(engine) as session, http:
        offer = Offer(user_id=1, url=address, title=address, company="")
        session.add(offer)
        describe_offer(session, offer, data_dir, http, html=page)
        session.commit()
        return session.get_one(Offer, offer.id)


def test_a_workday_page_naming_a_legal_entity_takes_the_brand_its_site_spells(
    engine: Engine, tmp_path: Path
):
    offer = _describe_at(engine, tmp_path, WORKDAY.format(site="NorthwindExternalCareer"), ENTITY)

    assert offer.company == "Northwind"


def test_that_offer_finds_the_logo_already_kept_under_the_brand(engine: Engine, tmp_path: Path):
    (tmp_path / LOGOS_DIR).mkdir()
    (tmp_path / LOGOS_DIR / "northwind.png").write_bytes(PNG)

    offer = _describe_at(engine, tmp_path, WORKDAY.format(site="NorthwindExternalCareer"), ENTITY)

    assert offer.logo == "northwind.png"


def test_a_workday_page_whose_name_does_not_spell_the_site_keeps_its_name(
    engine: Engine, tmp_path: Path
):
    offer = _describe_at(engine, tmp_path, WORKDAY.format(site="FabrikamCareers"), "Contoso SAS")

    assert offer.company == "Contoso SAS"


def test_a_page_off_workday_keeps_its_name(engine: Engine, tmp_path: Path):
    url = "https://careers.example.org/NorthwindExternalCareer/job/Paris/Data-engineer_JR-100"

    assert _describe_at(engine, tmp_path, url, ENTITY).company == ENTITY
