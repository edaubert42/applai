"""« Scanner l'offre »: the Offer reader reads the title and company of a page with no JSON-LD,
creating nothing; the preview and the click use them, and find a known offer by its URL, else by
its company and title. The real app on a real database; the network and the models are mocked."""

import json
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session
from test_copilot import EXTENSION, EXTENSION_ID, NOON  # type: ignore[import-not-found]

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import AgentRun, Application, Label, Offer
from applai.watch.scan import Watch

URL = "https://careers.example.org/brasserie-lumen/jobs/4521"
LINKEDIN = "https://www.linkedin.com/jobs/view/4012345600/"
TEXT = "La Brasserie Lumen recrute un chef de rang pour sa salle de Lyon."
PAGE = f"<html><head><title>Offre 4521</title></head><body><main><p>{TEXT}</p></main></html>"
POSTING = {"@type": "JobPosting", "title": "Chef de rang H/F", "description": f"<p>{TEXT}</p>",
           "hiringOrganization": {"@type": "Organization", "name": "Brasserie Lumen"}}  # fmt: skip
LD = f'<script type="application/ld+json">{json.dumps(POSTING)}</script>'
JSON_LD = PAGE.replace("</head>", f"{LD}</head>")
SCANNED = {"title": "Chef de rang", "company": "Brasserie Lumen"}
FOUND = {"offer": True, **SCANNED}
FAILED = AgentError("offer_reader", FailureKind.TIMEOUT)


def _answer(output: dict[str, Any]) -> AgentResult:
    return AgentResult(output=output, usage=Usage(model="claude-haiku-5-5"))


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    write_profile_without_cv_sources(tmp_path)
    engine = open_database(tmp_path)
    yield engine
    engine.dispose()


def _client(
    tmp_path: Path, backend: FakeBackend,
    serve: Callable[[httpx2.Request], httpx2.Response] = lambda _: httpx2.Response(404),
) -> TestClient:  # fmt: skip
    http = httpx2.Client(transport=httpx2.MockTransport(serve))
    watch = Watch(http=http, runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(tmp_path, frontend_dir=tmp_path / "none", watch=watch, clock=lambda: NOON)
    return TestClient(app, base_url="http://127.0.0.1")


def _post(client: TestClient, path: str, html: str = PAGE, url: str = URL, **more: Any) -> Any:
    body = {"url": url, "html": html, **more}
    return client.post(f"/api/browser/copilot{path}", json=body, headers=EXTENSION)


def _click(client: TestClient, html: str = PAGE, url: str = URL, **scanned: str) -> Any:
    return _post(client, "", html, url, tab_id=812, language="fr", photo="auto", **scanned)


def _counts(engine: Engine) -> list[int]:
    with Session(engine) as session:
        return [session.scalar(select(func.count()).select_from(model)) or 0
                for model in (Offer, Application, Label, AgentRun)]  # fmt: skip


def _known(engine: Engine, state: str) -> tuple[int, int]:
    """The fictional Brasserie Lumen's offer found on LinkedIn, its application in state."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=LINKEDIN, title="Chef de rang (H/F)",
                      company="Brasserie Lumen", state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state)
        session.add(application)
        session.flush()
        return offer.id, application.id


def test_a_scan_gives_title_and_company_creating_nothing_then_preview_and_click_use_them(
    tmp_path: Path, engine: Engine
):
    backend = FakeBackend([_answer(FOUND)])

    with _client(tmp_path, backend) as client:
        unscanned = _post(client, "/preview").json()
        read = _post(client, "/read-offer")
        after_read = _counts(engine)
        preview = _post(client, "/preview", **read.json()).json()
        started = _click(client, **read.json())

    assert unscanned["refusal"]["status"] == 404
    assert (read.status_code, read.json()) == (200, SCANNED)
    assert after_read == [0, 0, 0, 0]  # nothing created, and no run recorded: it has no offer
    [spec] = backend.specs
    assert (spec.name, spec.model, spec.effort) == ("offer_reader", "claude-haiku-5-5", "low")
    assert TEXT in json.loads(spec.input)["text"]
    assert (preview["refusal"], preview["title"], preview["company"]) == (
        None, "Chef de rang", "Brasserie Lumen")  # fmt: skip
    assert started.status_code == 202
    with Session(engine) as session:
        offer = session.scalars(select(Offer)).one()
    assert (offer.url, offer.origin, offer.title, offer.company) == (
        URL, "manual", "Chef de rang", "Brasserie Lumen")  # fmt: skip
    assert _counts(engine)[:2] == [1, 1]


@pytest.mark.parametrize(
    "output",
    [{"offer": False, "title": None, "company": None},
     {"offer": True, "title": "Chef de rang", "company": None}],
)  # fmt: skip
def test_a_page_the_agent_finds_no_offer_in_answers_404_and_creates_nothing(
    tmp_path: Path, engine: Engine, output: dict[str, Any]
):
    with _client(tmp_path, FakeBackend([_answer(output)])) as client:
        read = _post(client, "/read-offer")

    assert (read.status_code, read.json()["detail"]) == (404, "Pas d'offre sur cette page.")
    assert _counts(engine) == [0, 0, 0, 0]


def test_a_failed_model_call_answers_its_error_creates_nothing_and_a_second_click_calls_again(
    tmp_path: Path, engine: Engine
):
    backend = FakeBackend([FAILED, _answer(FOUND)])

    with _client(tmp_path, backend) as client:
        failed = _post(client, "/read-offer")
        after_failure = _counts(engine)
        again = _post(client, "/read-offer")

    assert (failed.status_code, failed.json()["detail"]) == (502, str(FAILED))
    assert after_failure == [0, 0, 0, 0]
    assert (again.status_code, again.json()) == (200, SCANNED)
    assert len(backend.specs) == 2


# Another URL, the same company and title: from the JSON-LD, or from a scan.
SAME_OFFER = [pytest.param(JSON_LD, {}, id="json-ld"), pytest.param(PAGE, SCANNED, id="scan")]


@pytest.mark.parametrize(("html", "scanned"), SAME_OFFER)
def test_an_offer_sent_from_another_url_is_a_duplicate_for_the_preview_and_the_click(
    tmp_path: Path, engine: Engine, html: str, scanned: dict[str, str]
):
    offer_id, application_id = _known(engine, "sent")
    before = _counts(engine)

    with _client(tmp_path, FakeBackend([])) as client:
        preview = _post(client, "/preview", html, **scanned).json()
        click = _click(client, html, **scanned)

    duplicate = {"duplicate": {
        "offer_id": offer_id, "application_id": application_id, "title": "Chef de rang (H/F)",
        "company": "Brasserie Lumen"}}  # fmt: skip
    assert preview["refusal"] == {"status": 409, "detail": duplicate}
    assert (click.status_code, click.json()["detail"]) == (409, duplicate)
    assert _counts(engine) == before


@pytest.mark.parametrize(("html", "scanned"), SAME_OFFER)
def test_an_offer_in_progress_from_another_url_is_taken_over_by_the_click(
    tmp_path: Path, engine: Engine, html: str, scanned: dict[str, str]
):
    offer_id, application_id = _known(engine, "created")
    before = _counts(engine)

    with _client(tmp_path, FakeBackend([])) as client:
        preview = _post(client, "/preview", html, **scanned).json()
        click = _click(client, html, **scanned)
        status = client.get("/api/browser/copilot", params={"url": URL, **SCANNED})

    assert (preview["offer_id"], preview["application_id"], preview["refusal"]) == (
        offer_id, application_id, None)  # fmt: skip
    assert (click.status_code, click.json()) == (
        202, {"offer_id": offer_id, "application_id": application_id})  # fmt: skip
    assert _counts(engine) == before
    assert (status.status_code, status.json()["application_id"]) == (200, application_id)


def test_two_overlapping_clicks_on_one_new_offer_at_two_urls_create_one_offer(
    tmp_path: Path, engine: Engine
):
    fetching, go = threading.Event(), threading.Event()

    def serve(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/favicon.ico" and not go.is_set():  # the first click's logo
            fetching.set()
            go.wait(10)
        return httpx2.Response(404)

    with _client(tmp_path, FakeBackend([]), serve) as client, ThreadPoolExecutor(2) as pool:
        first = pool.submit(_click, client, **SCANNED)
        assert fetching.wait(10)  # the first click has written its offer, not committed it
        second = pool.submit(_click, client, url=f"{URL}?src=board", **SCANNED)
        time.sleep(0.5)
        go.set()
        answers = [first.result(30), second.result(30)]

    assert [answer.status_code for answer in answers] == [202, 202]
    assert answers[0].json() == answers[1].json()  # the second click took the first's
    assert _counts(engine)[:2] == [1, 1]
