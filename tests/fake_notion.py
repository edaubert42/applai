"""A fake Notion, at the HTTP boundary, and the rows and data directory the Notion tests share."""

import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.app import create_app
from applai.models import Application, Offer
from applai.orchestrator import ApplicationState

TOKEN = "fictional-token"
DATABASE_ID = "0f1e2d3c-4b5a-4968-8776-655443322110"
NOTION_YAML = f"""\
database_id: {DATABASE_ID}
properties:
  url: Lien
  title: Poste
  company: Entreprise
  status: Statut
"""
DATA_ENGINEER = "https://jobs.example.org/brindille-logistique/data-engineer"
ANALYST = "https://jobs.example.org/atelier-casoar/analyste-donnees"
ML_ENGINEER = "https://jobs.example.org/verger-numerique/ml-engineer"
PAGE_ID = "11111111-1111-4111-8111-111111111111"


def notion_row(
    url: str,
    title: str,
    company: str,
    status: str | None,
    kind: str = "status",
    *,
    page_id: str = PAGE_ID,
    sent_date: str | None = None,
) -> dict[str, Any]:
    """A page of the Notion database, as the API returns it."""
    props: dict[str, Any] = {
        "Lien": {"type": "url", "url": url},
        "Poste": {"type": "title", "title": [{"plain_text": title}]},
        "Entreprise": {"type": "select", "select": {"name": company}},
        "Statut": {"type": kind, kind: status and {"name": status}},
    }
    if sent_date is not None:
        props["Date"] = {"type": "date", "date": {"start": sent_date} if sent_date else None}
    return {"object": "page", "id": page_id, "properties": props}


ROWS = [
    notion_row(DATA_ENGINEER, "Data engineer", "Brindille Logistique", "Envoyée"),
    notion_row(ANALYST, "Analyste données", "Atelier Casoar", "Entretien"),
]


class FakeNotion(ThreadingHTTPServer):
    """Notion's API at the HTTP boundary: serves rows one per page, records each request."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.rows = list(ROWS)
        self.answer: tuple[int, dict[str, Any]] | None = None  # replaces the rows if set
        self.cursor_answers: dict[str, tuple[int, dict[str, Any]]] = {}
        self.write_answer: tuple[int, dict[str, Any]] | None = None
        self.upload_answer: tuple[int, dict[str, Any]] | None = None
        self.uploads: dict[str, bytes] = {}
        self.dropped: set[str] = set()  # paths whose connection closes with no answer
        self.status_type: str = "status"
        self.property_types: dict[str, str] = {}
        self.methods: list[str] = []
        self.on_query: Callable[[], None] = lambda: None  # runs in the server's thread
        self.requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PATCH(self) -> None:
        self._handle("PATCH")

    def _handle(self, method: str) -> None:
        notion = cast(FakeNotion, self.server)
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        ctype = self.headers.get("Content-Type", "")
        body: dict[str, Any] = (
            json.loads(raw) if raw and ctype.startswith("application/json") else {}
        )
        notion.methods.append(method)
        notion.requests.append((self.path, dict(self.headers), body))
        if self.path in notion.dropped:
            self.close_connection = True
            return
        status, answer = _reply(notion, method, self.path, body, raw)
        content = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format: str, *args: Any) -> None:
        pass


def _reply(
    notion: FakeNotion, method: str, path: str, body: dict[str, Any], raw: bytes = b""
) -> tuple[int, Any]:
    if path.endswith("/query"):
        notion.on_query()
        cursor = body.get("start_cursor")
        if isinstance(cursor, str) and cursor in notion.cursor_answers:
            return notion.cursor_answers[cursor]
        flt = body.get("filter")
        rows = notion.rows
        if flt:
            p, uflt = flt["property"], flt["url"]
            if "equals" in uflt:
                rows = [r for r in rows if r["properties"].get(p, {}).get("url") == uflt["equals"]]
            elif "contains" in uflt:
                needle = uflt["contains"].lower()
                rows = [
                    r
                    for r in rows
                    if needle in (r["properties"].get(p, {}).get("url") or "").lower()
                ]
        return notion.answer or (200, _page(rows, int(body.get("start_cursor", 0))))
    if method == "GET" and path.startswith("/v1/databases/"):
        props = {name: {"type": kind} for name, kind in notion.property_types.items()}
        props.setdefault("Statut", {"type": notion.status_type})
        return notion.answer or (200, {"object": "database", "properties": props})
    if method == "POST" and path == "/v1/file_uploads":
        if notion.upload_answer:
            return notion.upload_answer
        if body.get("content_type") == "image/x-icon":  # Notion refuses this name for .ico
            return 400, {"object": "error", "code": "validation_error"}
        uid = f"fu-{len(notion.uploads) + 1}"
        notion.uploads[uid] = b""
        return 200, {"object": "file_upload", "id": uid, "status": "pending"}
    if method == "POST" and path.startswith("/v1/file_uploads/") and path.endswith("/send"):
        if notion.upload_answer:
            return notion.upload_answer
        uid = path.split("/")[3]
        notion.uploads[uid] = raw
        return 200, {"object": "file_upload", "id": uid, "status": "uploaded"}
    if forced := notion.write_answer or notion.answer:
        return forced
    if method == "POST" and path == "/v1/pages":
        page: dict[str, Any] = {
            "object": "page",
            "id": f"p-{len(notion.rows) + 1}",
            "properties": {name: _as_read(value) for name, value in body["properties"].items()},
        }
        if "icon" in body:
            page["icon"] = body["icon"]
        notion.rows.append(page)
        return 200, page
    if method in ("GET", "PATCH") and path.startswith("/v1/pages/"):
        pid = path.removeprefix("/v1/pages/")
        for row in notion.rows:
            if row["id"] == pid:
                written = body.get("properties", {})
                row["properties"].update({name: _as_read(value) for name, value in written.items()})
                if "icon" in body:
                    row["icon"] = body["icon"]
                return 200, row
    return 404, {"object": "error", "code": "object_not_found"}


def _as_read(written: dict[str, Any]) -> dict[str, Any]:
    """A property as the API returns it once written: with its type and the parts' plain_text."""
    (kind, value), *_ = written.items()
    if isinstance(value, list):
        parts = cast(list[dict[str, Any]], value)
        value = [{**part, "plain_text": part["text"]["content"]} for part in parts]
    return {"type": kind, kind: value}


def _page(rows: list[dict[str, Any]], start: int) -> dict[str, Any]:
    more = start + 1 < len(rows)
    return {
        "object": "list",
        "results": rows[start : start + 1],
        "has_more": more,
        "next_cursor": str(start + 1) if more else None,
    }


@pytest.fixture
def notion() -> Iterator[FakeNotion]:
    server = FakeNotion()
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield server
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "notion.yaml").write_text(NOTION_YAML)
    monkeypatch.setenv("APPLAI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("APPLAI_NOTION_TOKEN", TOKEN)
    return tmp_path


@pytest.fixture
def client(
    data_dir: Path, engine: Engine, notion: FakeNotion, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setattr("applai.notion.client.NOTION_API", notion.url)
    notion.rows = [notion_row(DATA_ENGINEER, "Data Engineer", "Brindille", "Candidature envoyée")]
    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def sent_notion_application(
    engine: Engine, title: str, url: str, *, letter: bool | None = None, company: str = "Brindille"
) -> int:
    """A sent application of a fictional offer; letter says whether its form got a letter."""
    application = Application(user_id=1, offer_id=0, state=ApplicationState.SENT)
    if letter is not None:
        application.form_fields = [
            {"label": "CV", "type": "file", "required": True, "options": []},
            {"label": "Lettre", "type": "file", "required": False, "options": []},
        ]
        application.fill_plan = [
            {"field": 0, "kind": "attach", "value": "cv"},
            {"field": 1, "kind": "attach", "value": "cover_letter"},
        ]
        application.filled_fields = [
            {"field": 0, "file": "cv.pdf"},
            {"field": 1, "file": "cover_letter.pdf" if letter else None},
        ]
    with Session(engine) as session:
        offer = Offer(user_id=1, url=url, title=title, company=company)
        session.add(offer)
        session.flush()
        application.offer_id = offer.id
        session.add(application)
        session.commit()
        return application.id
