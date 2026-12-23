"""At the end of a scan, the Notion row of a sent application gets its company's logo when it has
no icon (#1398): the real app and database, against a fake Notion."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fake_notion import NOTION_YAML, FakeNotion, notion_row
from fake_notion import notion as notion  # fixture
from fastapi import FastAPI
from fastapi.testclient import TestClient
from scan_setup import CARD, scanner_of, seed_rows
from scan_setup import app as app  # fixtures
from scan_setup import clock as clock
from scan_setup import data_dir as data_dir
from scan_setup import network as network

from applai.agents import AgentResult, AgentSpec, FakeBackend, Usage
from applai.models import Application, Offer
from applai.offers.triage import TRIAGE_MODEL
from applai.orchestrator import ApplicationState

SITE = "https://jobs.example.org"
PNG = b"\x89PNG\r\n\x1a\nfictional-"
OWN_ICON = {"type": "emoji", "emoji": "\N{SEEDLING}"}
NOT_WRITTEN = "notion_logos_not_written"


class Backend(FakeBackend):
    """A backend that runs on_run, in the scan's thread, as its agent starts."""

    on_run: Callable[[], object] = staticmethod(lambda: None)

    def run(self, spec: AgentSpec) -> AgentResult:
        self.on_run()
        return super().run(spec)


@pytest.fixture
def backend() -> Backend:
    usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
    return Backend([AgentResult(output=CARD, usage=usage)])


@pytest.fixture(autouse=True)
def configured(data_dir: Path, notion: FakeNotion, monkeypatch: pytest.MonkeyPatch) -> None:
    (data_dir / "notion.yaml").write_text(NOTION_YAML)
    monkeypatch.setenv("APPLAI_NOTION_TOKEN", "fictional-token")
    monkeypatch.setattr("applai.notion.client.NOTION_API", notion.url)
    notion.rows = []


def _application(
    data_dir: Path,
    notion: FakeNotion,
    company: str,
    state: ApplicationState = ApplicationState.SENT,
    *,
    logo: bool = True,
) -> dict[str, Any]:
    """An application added by hand, and its Notion row, which has no icon."""
    slug = company.lower()
    offer = Offer(
        user_id=1,
        url=f"{SITE}/{slug}",
        title="Analyste",
        company=company,
        origin="manual",
        state="accepted",
    )
    [offer_id] = seed_rows(data_dir, offer)
    seed_rows(data_dir, Application(user_id=1, offer_id=offer_id, state=state))
    if logo:
        (data_dir / "logos").mkdir(exist_ok=True)
        (data_dir / "logos" / f"{slug}.png").write_bytes(PNG + slug.encode())
    row = notion_row(f"{SITE}/{slug}", "Analyste", company, "Entretien", page_id=f"page-{slug}")
    notion.rows.append(row)
    return row


def _scan(client: TestClient) -> list[str]:
    """Wait for the scan, the one at startup or the one just asked; its errors on Notion."""
    scanner_of(client).wait()
    errors = client.get("/api/scan").json()["last_scan"]["errors"]
    return [error for error in errors if error.startswith("notion_")]


def _client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url="http://127.0.0.1")


def _written(notion: FakeNotion) -> list[tuple[str, dict[str, Any]]]:
    return [
        (path, body)
        for method, (path, _, body) in zip(notion.methods, notion.requests, strict=True)
        if method == "PATCH"
    ]


def _on_logo_query(notion: FakeNotion, change: Any) -> None:
    """Run change once the scan's second read of the database, the logos', served its first row."""
    pages = 2 * len(notion.rows)  # one row per page, the first read is the sync's
    asked: list[None] = []

    def on_query() -> None:
        asked.append(None)
        if len(asked) == pages:
            change()

    notion.on_query = on_query


@pytest.mark.parametrize("state", [ApplicationState.SENT, ApplicationState.REFUSED])
def test_a_sent_applications_row_with_no_icon_gets_its_companys_logo_and_nothing_else(
    app: FastAPI, data_dir: Path, notion: FakeNotion, state: ApplicationState
):
    row = _application(data_dir, notion, "Northwind", state)

    with _client(app) as client:
        assert _scan(client) == []

    icon = {"type": "file_upload", "file_upload": {"id": "fu-1"}}
    assert row["icon"] == icon
    assert _written(notion) == [("/v1/pages/page-northwind", {"icon": icon})]  # its status stays
    assert PNG + b"northwind" in notion.uploads["fu-1"]


def test_a_row_with_an_icon_or_not_sent_or_whose_company_has_no_logo_is_left_alone(
    app: FastAPI, data_dir: Path, notion: FakeNotion
):
    _application(data_dir, notion, "Northwind")["icon"] = OWN_ICON
    _application(data_dir, notion, "Brume", ApplicationState.CREATED)
    _application(data_dir, notion, "Lupin", ApplicationState.DROPPED)
    _application(data_dir, notion, "Tamaris", logo=False)
    (data_dir / "logos" / "verger.png").write_bytes(PNG)  # the old workflow's row, not applAI's
    notion.rows.append(
        notion_row(f"{SITE}/verger", "Analyste", "Verger", "Envoyée", page_id="page-verger")
    )

    with _client(app) as client:
        assert _scan(client) == []

    assert _written(notion) == []
    assert notion.uploads == {}


def test_an_icon_the_row_gets_while_the_scan_runs_is_kept(
    app: FastAPI, data_dir: Path, notion: FakeNotion
):
    northwind = _application(data_dir, notion, "Northwind")
    brume = _application(data_dir, notion, "Brume")
    _on_logo_query(notion, lambda: northwind.update(icon=OWN_ICON))

    with _client(app) as client:
        assert _scan(client) == []

    assert northwind["icon"] == OWN_ICON
    assert brume["icon"]["type"] == "file_upload"


def test_a_row_that_fails_is_recorded_the_others_are_written_and_the_next_scan_tries_again(
    app: FastAPI, data_dir: Path, notion: FakeNotion
):
    northwind = _application(data_dir, notion, "Northwind")
    brume = _application(data_dir, notion, "Brume")
    _on_logo_query(notion, lambda: northwind.update(id="page-gone"))  # its own id answers 404

    with _client(app) as client:
        assert _scan(client) == [NOT_WRITTEN]
        assert "icon" not in northwind
        assert brume["icon"]["type"] == "file_upload"

        northwind["id"] = "page-northwind"
        assert client.post("/api/scan").status_code == 202
        assert _scan(client) == []

    assert northwind["icon"]["type"] == "file_upload"
    assert [path for path, _ in _written(notion)] == [  # Brume's is not written twice
        "/v1/pages/page-brume",
        "/v1/pages/page-northwind",
    ]


def test_a_notion_that_refuses_the_read_is_recorded_and_the_next_scan_tries_again(
    app: FastAPI, data_dir: Path, notion: FakeNotion
):
    row = _application(data_dir, notion, "Northwind")
    notion.answer = (503, {"object": "error"})

    with _client(app) as client:
        assert _scan(client) == [NOT_WRITTEN]
        assert "icon" not in row

        notion.answer = None
        assert client.post("/api/scan").status_code == 202
        assert _scan(client) == []

    assert row["icon"]["type"] == "file_upload"


def _look_alike(notion: FakeNotion, page_id: str) -> dict[str, Any]:
    """Another row of Northwind, for a close role applAI sent nothing to."""
    url = f"{SITE}/{page_id}"
    row = notion_row(url, "Analyste senior", "Northwind", "A postuler", page_id=page_id)
    notion.rows.append(row)
    return row


def test_a_look_alike_row_is_left_alone_when_the_offers_own_row_has_an_icon(
    app: FastAPI, data_dir: Path, notion: FakeNotion
):
    _application(data_dir, notion, "Northwind")["icon"] = OWN_ICON
    other = _look_alike(notion, "page-other")

    with _client(app) as client:
        assert _scan(client) == []

    assert "icon" not in other


def test_several_look_alike_rows_and_none_of_the_offers_own_are_left_alone(
    app: FastAPI, data_dir: Path, notion: FakeNotion
):
    notion.rows.remove(_application(data_dir, notion, "Northwind"))
    rows = [_look_alike(notion, "page-other"), _look_alike(notion, "page-another")]

    with _client(app) as client:
        assert _scan(client) == []

    assert all("icon" not in row for row in rows)


@pytest.mark.parametrize(("dropped", "other"), [("Northwind", "Brume"), ("Brume", "Northwind")])
def test_a_connection_dropped_on_a_row_is_recorded_the_other_is_written_and_it_is_tried_again(
    app: FastAPI, data_dir: Path, notion: FakeNotion, dropped: str, other: str
):
    rows = {name: _application(data_dir, notion, name) for name in ("Northwind", "Brume")}
    notion.dropped = {f"/v1/pages/page-{dropped.lower()}"}

    with _client(app) as client:
        assert _scan(client) == [NOT_WRITTEN]
        assert "icon" not in rows[dropped]
        assert rows[other]["icon"]["type"] == "file_upload"

        notion.dropped = set()
        assert client.post("/api/scan").status_code == 202
        assert _scan(client) == []

    assert rows[dropped]["icon"]["type"] == "file_upload"


@pytest.mark.parametrize("during", ["the last triage", "the logos"])
def test_a_scan_stopped_writes_no_logo_and_the_next_one_does(
    app: FastAPI, data_dir: Path, notion: FakeNotion, backend: Backend, during: str
):
    row = _application(data_dir, notion, "Northwind")
    stops: list[int] = []

    with _client(app) as client:
        scanner_of(client).wait()  # a scan before, so that the hooks have a client
        row.pop("icon")
        notion.methods.clear()
        notion.requests.clear()

        def stop() -> None:
            stops.append(client.post("/api/scan/stop").status_code)

        if during == "the last triage":
            offer = Offer(
                user_id=1,
                url=f"{SITE}/tamaris",
                title="Data engineer",
                company="Tamaris",
                state="described",
                description="Une offre.",
            )
            seed_rows(data_dir, offer)
            backend.on_run = stop
        else:
            _on_logo_query(notion, stop)
        assert client.post("/api/scan").status_code == 202
        assert _scan(client) == []
        assert (stops, _written(notion)) == ([204], [])
        assert "icon" not in row

        backend.on_run, notion.on_query = lambda: None, lambda: None
        assert client.post("/api/scan").status_code == 202
        assert _scan(client) == []

    assert row["icon"]["type"] == "file_upload"
