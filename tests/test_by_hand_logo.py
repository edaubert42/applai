"""A by-hand offer pasted from LinkedIn gets its company's logo from the company's own site: the
first URL of the pasted text that is not LinkedIn's, a job board's or an ATS's, when its host
holds the company's slug; the site's icons before its og:image.
The real app on a real database; the network is mocked."""

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.database import open_database
from applai.models import Offer, Scan
from applai.watch.scan import Watch

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
LINKEDIN = "https://www.linkedin.com/jobs/view/4100000001/"
SITE = "https://www.pivoine-analytics.example.org"
PNG, ICO = b"\x89PNG\r\n\x1a\nicon", b"\x00\x00\x01\x00favicon"
TEXT = (
    "Pivoine Analytics aide les bibliothèques à prêter mieux.\n"
    "Suivez-nous : https://www.linkedin.com/company/pivoine-analytics/ et"
    " https://jobs.lever.co/pivoine-analytics/42, ou sur https://www.welcometothejungle.com/fr.\n"
    f"En savoir plus : {SITE}/fr/a-propos."
)
PASTED = {"title": "Data engineer", "company": "Pivoine Analytics", "text": TEXT}
HOME = (
    '<html><head><meta property="og:image" content="/banner.jpg">'
    '<link rel="shortcut icon" href="/static/pivoine.png"></head><body>Pivoine</body></html>'
)

type Answer = httpx2.Response | type[httpx2.TransportError]


def _nothing(url: str) -> None:
    pass


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = open_database(tmp_path)
    with Session(engine) as session, session.begin():  # today's scan is done: none at startup
        now = datetime.now(UTC).replace(tzinfo=None)
        session.add(Scan(user_id=1, by_hand=False, started_at=now, finished_at=now, errors=[]))
    yield engine
    engine.dispose()


def _image(body: bytes, kind: str) -> httpx2.Response:
    return httpx2.Response(200, content=body, headers={"content-type": kind})


class _Network:
    """The network: each URL's answer, any other a 404; the URLs asked, in order."""

    def __init__(self, answers: dict[str, Answer], before: Callable[[str], Any] = _nothing) -> None:
        self.answers, self.before, self.asked = answers, before, list[str]()

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        self.asked.append(url)
        self.before(url)
        answer = self.answers.get(url, httpx2.Response(404))
        if isinstance(answer, type):
            raise answer("unreachable", request=request)
        return answer


def _client(tmp_path: Path, network: _Network) -> TestClient:
    http = httpx2.Client(transport=httpx2.MockTransport(network))
    watch = Watch(http=http, runner=AgentRunner(FakeBackend([])), ms_client_id=None)
    app = create_app(tmp_path, frontend_dir=tmp_path / "none", watch=watch, clock=lambda: NOON)
    return TestClient(app, base_url="http://127.0.0.1")


def _by_hand(client: TestClient, url: str = LINKEDIN, **pasted: str) -> Any:
    return client.post("/api/by-hand", json={"url": url, **(pasted or PASTED)})


def _offer(engine: Engine, url: str = LINKEDIN) -> Offer:
    with Session(engine) as session:
        return session.scalars(select(Offer).where(Offer.url == url)).one()


def test_an_offer_pasted_from_linkedin_gets_its_logo_from_its_companys_site(
    tmp_path: Path, engine: Engine
):
    network = _Network({f"{SITE}/": httpx2.Response(200, text=HOME),
                        f"{SITE}/static/pivoine.png": _image(PNG, "image/png")})  # fmt: skip

    with _client(tmp_path, network) as client:
        added = _by_hand(client)

    assert added.status_code == 201
    assert _offer(engine).logo == "pivoine-analytics.png"
    assert (tmp_path / "logos" / "pivoine-analytics.png").read_bytes() == PNG
    assert network.asked == [f"{SITE}/", f"{SITE}/static/pivoine.png"]  # LinkedIn, Lever, WTTJ: no


def test_the_sites_icons_are_tried_before_its_og_image(tmp_path: Path, engine: Engine):
    network = _Network({f"{SITE}/": httpx2.Response(200, text=HOME),
                        f"{SITE}/favicon.ico": _image(ICO, "image/x-icon"),
                        f"{SITE}/banner.jpg": _image(b"\xff\xd8banner", "image/jpeg")})  # fmt: skip

    with _client(tmp_path, network) as client:
        assert _by_hand(client).status_code == 201

    assert _offer(engine).logo == "pivoine-analytics.ico"
    assert network.asked == [f"{SITE}/", f"{SITE}/static/pivoine.png",
                             f"{SITE}/apple-touch-icon.png", f"{SITE}/favicon.ico"]  # fmt: skip


@pytest.mark.parametrize(
    "answers",
    [{}, {f"{SITE}/": httpx2.ConnectError, f"{SITE}/apple-touch-icon.png": httpx2.ReadTimeout,
          f"{SITE}/favicon.ico": httpx2.Response(500)},
     {f"{SITE}/": httpx2.Response(200, text=HOME),
      f"{SITE}/static/pivoine.png": httpx2.Response(200, text="<html>not an image</html>"),
      f"{SITE}/banner.jpg": httpx2.ConnectError},
     {f"{SITE}/": httpx2.Response(200, text='<link rel="icon" href="http://[broken/x.png">'
                                           '<link rel="icon" href="http://a b:port/x.png">')}],
    ids=["not_found", "unreachable", "no_image", "broken_links"],
)  # fmt: skip
def test_a_logo_that_cannot_be_downloaded_leaves_the_offer_added_without_one(
    tmp_path: Path, engine: Engine, answers: dict[str, Answer]
):
    network = _Network(answers)

    with _client(tmp_path, network) as client:
        added = _by_hand(client)
        again = _by_hand(client)

    assert (added.status_code, again.status_code) == (201, 409)  # a retry adds nothing twice
    offer = _offer(engine)
    assert (offer.state, offer.title, offer.company, offer.description, offer.logo) == (
        "accepted", "Data engineer", "Pivoine Analytics", TEXT, None)  # fmt: skip
    assert offer.detail_error is None
    assert not (tmp_path / "logos").exists()
    assert f"{SITE}/" in network.asked  # it was tried, once
    assert network.asked.count(f"{SITE}/") == 1


@pytest.mark.parametrize(
    "text",
    ["Pivoine Analytics aide les bibliothèques : https://www.linkedin.com/company/pivoine-analytics/"
     " et https://pivoine-analytics.recruitee.com/o/data-engineer.",
     "Pivoine Analytics aide les bibliothèques à prêter mieux.",
     f"Lu sur https://www.example.org/blog/bibliotheques puis {SITE}/fr."],
    ids=["only_linkedin_and_ats", "no_url", "host_without_the_slug"],
)  # fmt: skip
def test_a_pasted_text_with_no_site_of_the_company_downloads_nothing(
    tmp_path: Path, engine: Engine, text: str
):
    network = _Network({f"{SITE}/": httpx2.Response(200, text=HOME),
                        f"{SITE}/static/pivoine.png": _image(PNG, "image/png")})  # fmt: skip

    with _client(tmp_path, network) as client:
        added = _by_hand(client, **{**PASTED, "text": text})

    assert added.status_code == 201
    assert network.asked == []
    assert _offer(engine).logo is None


def test_an_offer_with_a_logo_or_whose_company_has_one_downloads_nothing(
    tmp_path: Path, engine: Engine
):
    other = "https://www.linkedin.com/jobs/view/4100000002/"
    with Session(engine) as session, session.begin():  # read from LinkedIn, logo found then
        session.add(Offer(user_id=1, url=other, title="Data analyst", company="Brightlake",
                          logo="brightlake.png"))  # fmt: skip
    (tmp_path / "logos").mkdir()
    (tmp_path / "logos" / "pivoine-analytics.ico").write_bytes(ICO)
    network = _Network(
        {
            f"{SITE}/": httpx2.Response(200, text=HOME),
            f"{SITE}/static/pivoine.png": _image(PNG, "image/png"),
            "https://www.brightlake.example.org/": httpx2.Response(200, text=HOME),
        }
    )
    brightlake = TEXT.replace(SITE, "https://www.brightlake.example.org")

    with _client(tmp_path, network) as client:
        cached = _by_hand(client)
        own = _by_hand(client, other, title="Data analyst", company="Brightlake", text=brightlake)

    assert (cached.status_code, own.status_code) == (201, 201)
    assert network.asked == []
    assert (_offer(engine, other).logo, _offer(engine).logo) == ("brightlake.png", None)
    assert (tmp_path / "logos" / "pivoine-analytics.ico").read_bytes() == ICO
    assert not (tmp_path / "logos" / "brightlake.png").exists()


def test_two_offers_of_a_company_added_at_once_both_get_its_logo(tmp_path: Path, engine: Engine):
    both_asked = threading.Barrier(2, timeout=10)

    def before(url: str) -> None:
        if url == f"{SITE}/static/pivoine.png":  # neither has written its logo yet
            both_asked.wait()

    answers: dict[str, Answer] = {
        f"{SITE}/": httpx2.Response(200, text=HOME),
        f"{SITE}/static/pivoine.png": _image(PNG, "image/png"),
    }
    network = _Network(answers, before)
    urls = [LINKEDIN, "https://www.linkedin.com/jobs/view/4100000002/"]

    with _client(tmp_path, network) as client, ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(_by_hand, client, url) for url in urls]
        statuses = [call.result(30).status_code for call in calls]

    assert statuses == [201, 201]
    assert [_offer(engine, url).logo for url in urls] == ["pivoine-analytics.png"] * 2
    assert sorted(path.name for path in (tmp_path / "logos").iterdir()) == ["pivoine-analytics.png"]
    assert (tmp_path / "logos" / "pivoine-analytics.png").read_bytes() == PNG
