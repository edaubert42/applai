"""A job board's og:image or favicon is never taken for a company's logo: a page of HelloWork,
LesJeudis, Lever or Google's consent page gives none, and a logo whose bytes are another company's
file in logos/ is not kept. The posting's own logo, or a company page's image, is kept.
Real database and migrations; the network is mocked."""

import json
from collections.abc import Iterator
from pathlib import Path

import httpx2
import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.database import open_database
from applai.models import Offer
from applai.watch.details import LOGOS_DIR, describe_offers

PNG = b"\x89PNG\r\n\x1a\nboard"
OWN = b"\x89PNG\r\n\x1a\nown"
HEAD = '<meta property="og:image" content="/banner.png"><link rel="icon" href="/icon.png">'
PAGE = f"<html><head>{HEAD}</head><body><main>Rejoignez Pivoine Analytics.</main></body></html>"
POSTING = {
    "@type": "JobPosting",
    "title": "Data engineer",
    "description": "<p>Rejoignez Pivoine Analytics.</p>",
    "hiringOrganization": {"@type": "Organization", "name": "Pivoine Analytics",
                           "logo": "https://cdn.example.org/pivoine.png"},
}  # fmt: skip
POSTING_PAGE = (
    f'<html><head>{HEAD}<script type="application/ld+json">{json.dumps(POSTING)}</script>'
    "</head><body><p>Autre</p></body></html>"
)
CONSENT = "https://consent.google.com/ml?continue=https://pivoine.example.org/jobs/1"


class Network:
    """The network: pages by URL, every image URL an image; the URLs asked, in order."""

    def __init__(self, pages: dict[str, httpx2.Response], image: bytes = PNG) -> None:
        self.pages, self.image, self.asked = pages, image, list[str]()

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        self.asked.append(url)
        if url in self.pages:
            return self.pages[url]
        if url.endswith((".png", ".ico")):
            return httpx2.Response(200, content=self.image, headers={"content-type": "image/png"})
        return httpx2.Response(404)

    def images(self) -> list[str]:
        return [url for url in self.asked if url.endswith((".png", ".ico"))]


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = open_database(tmp_path)
    yield engine
    engine.dispose()


def _offer(engine: Engine, url: str, company: str = "Pivoine Analytics") -> int:
    with Session(engine) as session:
        offer = Offer(user_id=1, url=url, title="Data engineer", company=company)
        session.add(offer)
        session.commit()
        return offer.id


def _describe(engine: Engine, tmp_path: Path, network: Network) -> list[str]:
    with (
        Session(engine) as session,
        httpx2.Client(transport=httpx2.MockTransport(network), follow_redirects=True) as http,
    ):
        return describe_offers(session, tmp_path, http).errors


def _logo(engine: Engine, offer_id: int) -> str | None:
    with Session(engine) as session:
        return session.get_one(Offer, offer_id).logo


def _html(body: str) -> httpx2.Response:
    return httpx2.Response(200, text=body, headers={"content-type": "text/html"})


@pytest.mark.parametrize(
    "url",
    ["https://www.hellowork.com/fr-fr/emplois/1.html",
     "https://www.lesjeudis.com/offers/abc123",
     "https://jobs.lever.co/pivoine-analytics/42"],
    ids=["hellowork", "lesjeudis", "lever"],
)  # fmt: skip
def test_a_board_page_with_only_its_own_image_gives_no_logo(
    engine: Engine, tmp_path: Path, url: str
):
    network = Network({
        url: _html(PAGE),
        "https://api.lesjeudis.com/api/v1/offers/abc123": httpx2.Response(
            200, json={"status": "active"}),
    })  # fmt: skip
    offer_id = _offer(engine, url)

    assert _describe(engine, tmp_path, network) == []
    assert _describe(engine, tmp_path, network) == []  # a retry changes nothing

    assert _logo(engine, offer_id) is None
    assert network.images() == []
    assert not (tmp_path / LOGOS_DIR).exists()


def test_a_page_redirected_to_googles_consent_page_gives_no_logo(engine: Engine, tmp_path: Path):
    start = "https://pivoine.example.org/jobs/1"
    network = Network({
        start: httpx2.Response(302, headers={"location": CONSENT}),
        CONSENT: _html(PAGE.replace("Rejoignez", "Weiter zu Google, ")),
    })  # fmt: skip
    offer_id = _offer(engine, start)

    assert _describe(engine, tmp_path, network) == []

    assert _logo(engine, offer_id) is None
    assert network.images() == []


def test_a_board_page_whose_posting_gives_the_companys_logo_keeps_it(
    engine: Engine, tmp_path: Path
):
    url = "https://www.hellowork.com/fr-fr/emplois/2.html"
    network = Network({url: _html(POSTING_PAGE)}, image=OWN)
    offer_id = _offer(engine, url)

    _describe(engine, tmp_path, network)

    assert _logo(engine, offer_id) == "pivoine-analytics.png"
    assert network.images() == ["https://cdn.example.org/pivoine.png"]


def test_a_company_page_with_its_own_image_keeps_it(engine: Engine, tmp_path: Path):
    url = "https://pivoine.example.org/jobs/3"
    network = Network({url: _html(PAGE)}, image=OWN)
    offer_id = _offer(engine, url)

    _describe(engine, tmp_path, network)

    assert _logo(engine, offer_id) == "pivoine-analytics.png"
    assert (tmp_path / LOGOS_DIR / "pivoine-analytics.png").read_bytes() == OWN


def test_a_logo_equal_to_another_companys_file_is_not_kept(engine: Engine, tmp_path: Path):
    (tmp_path / LOGOS_DIR).mkdir()
    (tmp_path / LOGOS_DIR / "brightlake.png").write_bytes(PNG)
    url = "https://pivoine.example.org/jobs/4"
    network = Network({url: _html(PAGE)})  # every image is the bytes of brightlake.png
    offer_id = _offer(engine, url)

    assert _describe(engine, tmp_path, network) == []

    assert _logo(engine, offer_id) is None
    assert [path.name for path in (tmp_path / LOGOS_DIR).iterdir()] == ["brightlake.png"]
    assert len(network.images()) == 3  # each candidate was tried: banner, icon, favicon


def test_the_next_candidate_is_taken_when_the_first_equals_another_companys_file(
    engine: Engine, tmp_path: Path
):
    (tmp_path / LOGOS_DIR).mkdir()
    (tmp_path / LOGOS_DIR / "brightlake.png").write_bytes(PNG)
    url = "https://pivoine.example.org/jobs/5"

    def serve(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/jobs/5":
            return _html(PAGE)
        body = {"/banner.png": PNG, "/icon.png": OWN}.get(path)
        if body is None:
            return httpx2.Response(404)
        return httpx2.Response(200, content=body, headers={"content-type": "image/png"})

    offer_id = _offer(engine, url)
    with Session(engine) as session, httpx2.Client(transport=httpx2.MockTransport(serve)) as http:
        describe_offers(session, tmp_path, http)

    assert _logo(engine, offer_id) == "pivoine-analytics.png"
    assert (tmp_path / LOGOS_DIR / "pivoine-analytics.png").read_bytes() == OWN
