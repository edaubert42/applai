import json
import threading
from collections.abc import Callable, Iterator
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.app import create_app
from applai.database import open_database
from applai.form.validation import write_sent_in_background
from applai.models import Application, Offer, OfferOrigin, StateChange
from applai.orchestrator import ApplicationState
from applai.watch.notion import (
    _AMBIGUOUS_MATCH,  # pyright: ignore[reportPrivateUsage]
    _FOUND_BY_APPLAI,  # pyright: ignore[reportPrivateUsage]
    NotionError,
    SyncReport,
    last_write_status,
    record_sent,
    same_offer,
    sync_notion,
)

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


def _row(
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
    _row(DATA_ENGINEER, "Data engineer", "Brindille Logistique", "Envoyée"),
    _row(ANALYST, "Analyste données", "Atelier Casoar", "Entretien"),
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
    if method == "PATCH" and path.startswith("/v1/pages/"):
        pid = path.removeprefix("/v1/pages/")
        for row in notion.rows:
            if row["id"] == pid:
                row["properties"].update(body.get("properties", {}))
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
def engine(data_dir: Path) -> Iterator[Engine]:
    engine = open_database(data_dir)
    yield engine
    engine.dispose()


def _sync(engine: Engine, notion: FakeNotion) -> SyncReport:
    with Session(engine) as session:
        report = sync_notion(session, base_url=notion.url)
        session.commit()
    return report


def _offers(engine: Engine) -> dict[str, tuple[Any, ...]]:
    with Session(engine) as session:
        return {
            offer.url: (
                offer.title,
                offer.company,
                offer.origin,
                offer.notion_status,
                offer.state,
                offer.updated_at,
            )
            for offer in session.scalars(select(Offer))
        }


def _count(engine: Engine, model: type[Application | StateChange]) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


def test_a_notion_response_creates_old_workflow_offers_with_their_status_and_no_state_change(
    engine: Engine, notion: FakeNotion
):
    report = _sync(engine, notion)

    assert {url: values[:5] for url, values in _offers(engine).items()} == {
        DATA_ENGINEER: ("Data engineer", "Brindille Logistique", "old_workflow", "Envoyée", "new"),
        ANALYST: ("Analyste données", "Atelier Casoar", "old_workflow", "Entretien", "new"),
    }
    assert _count(engine, Application) == _count(engine, StateChange) == 0
    assert report == SyncReport(created=2, updated=0, unchanged=0, errors=())
    # Read only, through the pinned API version, one request per page of results.
    paths = {path for path, _, _ in notion.requests}
    assert paths == {f"/v1/databases/{DATABASE_ID}/query"}
    assert [body.get("start_cursor") for _, _, body in notion.requests] == [None, "1"]
    for _, headers, _ in notion.requests:
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        assert headers["Notion-Version"] == "2022-06-28"


def test_a_row_whose_url_is_known_updates_that_offer_instead_of_creating_a_second_one(
    engine: Engine, notion: FakeNotion
):
    with Session(engine) as session:
        # Found by applAI's own watch: Notion never takes it over.
        session.add(Offer(user_id=1, url=DATA_ENGINEER, title="Data eng.", company="Brindille"))
        session.commit()
    _sync(engine, notion)
    notion.rows[1] = _row(ANALYST, "Analyste données senior", "Atelier Casoar", "Refusée")

    report = _sync(engine, notion)

    offers = {url: values[:5] for url, values in _offers(engine).items()}
    assert offers == {
        DATA_ENGINEER: ("Data engineer", "Brindille Logistique", "applai", None, "new"),
        ANALYST: ("Analyste données senior", "Atelier Casoar", "old_workflow", "Refusée", "new"),
    }
    assert report.created == 0 and report.updated == 1
    assert report.errors == (
        "row 1: an offer applAI found itself; only its title and company follow Notion",
    )


LINKEDIN_APPLAI = "https://www.linkedin.com/comm/jobs/view/4100000001/"
LINKEDIN_NOTION = "https://www.linkedin.com/jobs/view/4100000001/"
JOBTEASER_ID = "0b1c2d3e-0000-4000-8000-000000000001"
JOBTEASER_APPLAI = f"https://www.jobteaser.com/fr/job-offers/{JOBTEASER_ID}-nordlys-stage-data"
JOBTEASER_NOTION = f"https://ecole-exemple.jobteaser.com/fr/job-offers/{JOBTEASER_ID}-nordlys-stage"
CAREERS_PAGE = "https://careers.example.org/nordlys-robotics/ai-engineer"


def _seed(engine: Engine, *offers: Offer) -> None:
    with Session(engine) as session:
        session.add_all(offers)
        session.commit()


def test_a_row_at_another_linkedin_url_of_the_same_job_id_finds_the_offer_applai_found(
    engine: Engine, notion: FakeNotion
):
    _seed(engine, Offer(user_id=1, url=LINKEDIN_APPLAI, title="AI Engineer", company="Nordlys"))
    notion.rows = [_row(LINKEDIN_NOTION, "AI Engineer", "Nordlys Robotics", "À préparer")]

    report = _sync(engine, notion)

    assert {url: values[2:4] for url, values in _offers(engine).items()} == {
        LINKEDIN_APPLAI: ("applai", None)
    }
    assert report.created == 0 and report.errors == (f"row 1: {_FOUND_BY_APPLAI}",)


def test_a_row_on_a_jobteaser_subdomain_finds_the_old_workflow_offer_and_its_status(
    engine: Engine, notion: FakeNotion
):
    _seed(
        engine,
        Offer(
            user_id=1,
            url=JOBTEASER_APPLAI,
            title="Stage data",
            company="Nordlys",
            origin=OfferOrigin.OLD_WORKFLOW,
        ),
    )
    notion.rows = [_row(JOBTEASER_NOTION, "Stage data", "Nordlys", "Candidature envoyée")]

    report = _sync(engine, notion)

    assert {url: values[2:4] for url, values in _offers(engine).items()} == {
        JOBTEASER_APPLAI: ("old_workflow", "Candidature envoyée")
    }
    assert report == SyncReport(created=0, updated=1, unchanged=0, errors=())


def test_a_row_with_the_same_company_and_title_finds_the_offer_whatever_its_url(
    engine: Engine, notion: FakeNotion
):
    _seed(
        engine,
        Offer(
            user_id=1,
            url="https://www.linkedin.com/jobs/view/4100000002/",
            title="AI Engineer H/F",
            company="Nordlys Robotics",
        ),
    )
    notion.rows = [_row(CAREERS_PAGE, "AI Engineer", "Nordlys Robotics", "À préparer")]

    _sync(engine, notion)
    second = _sync(engine, notion)

    assert list(_offers(engine)) == ["https://www.linkedin.com/jobs/view/4100000002/"]
    assert second.created == 0


def test_a_row_matching_two_offers_creates_nothing_changes_neither_and_is_reported(
    engine: Engine, notion: FakeNotion
):
    _seed(
        engine,
        Offer(user_id=1, url="https://a.example.org/1", title="AI Engineer", company="Nordlys"),
        Offer(user_id=1, url="https://b.example.org/2", title="AI engineer H/F", company="NORDLYS"),
    )
    before = _offers(engine)
    notion.rows = [_row(CAREERS_PAGE, "AI Engineer", "Nordlys", "Candidature envoyée")]

    for _ in range(2):  # a retry changes nothing either
        report = _sync(engine, notion)

        assert _offers(engine) == before
        assert report == SyncReport(0, 0, 0, (f"row 1: {_AMBIGUOUS_MATCH}",))


def test_a_row_of_another_company_or_title_still_creates_its_offer(
    engine: Engine, notion: FakeNotion
):
    _seed(engine, Offer(user_id=1, url=CAREERS_PAGE, title="Data Scientist", company="Nordlys"))
    notion.rows = [_row("https://x.example.org/1", "AI Engineer", "Nordlys", "À préparer")]

    report = _sync(engine, notion)

    assert report.created == 1 and len(_offers(engine)) == 2


def test_same_offer_is_one_jobteaser_offer_whatever_the_subdomain_and_not_another_uuid():
    other = JOBTEASER_NOTION.replace("0b1c2d3e", "0b1c2d3f")

    assert same_offer(JOBTEASER_APPLAI, JOBTEASER_NOTION)
    assert not same_offer(JOBTEASER_APPLAI, other)


WORKDAY = "https://exemple.wd3.myworkdayjobs.com"


def test_same_offer_is_one_workday_offer_whatever_the_locale_site_place_or_apply_suffix():
    one = f"{WORKDAY}/de-DE/Exemple_Careers/job/STG---DATA-ENGINEER_REQ-100"
    other = f"{WORKDAY}/en-US/exemple_careers/job/Paris/STG---DATA-ENGINEER_REQ-100/apply"
    numbered = f"{WORKDAY}/fr-FR/Careers/job/Lyon/Data-Analyst_R0012345/applyManually"

    assert same_offer(one, other) and same_offer(other, one)
    assert same_offer(numbered, f"{WORKDAY}/en-US/Careers/job/Data-Analyst_R0012345")


def test_same_offer_is_not_one_workday_offer_on_another_host_or_with_another_requisition():
    one = f"{WORKDAY}/en-US/Exemple_Careers/job/Paris/Data-Engineer_REQ-100"

    assert not same_offer(one, f"{WORKDAY}/en-US/Exemple_Careers/job/Paris/Data-Engineer_REQ-101")
    assert not same_offer(one, f"{WORKDAY}/en-US/Exemple_Careers/job/Paris/Data-Engineer_REQ-1000")
    assert not same_offer(one, one.replace("exemple.wd3", "autre.wd3"))
    assert not same_offer(one, one.replace("wd3", "wd5"))


def test_running_the_sync_twice_changes_nothing_the_second_time(engine: Engine, notion: FakeNotion):
    _sync(engine, notion)
    before = _offers(engine)

    report = _sync(engine, notion)

    assert _offers(engine) == before
    assert report == SyncReport(created=0, updated=0, unchanged=2, errors=())
    assert _count(engine, Application) == _count(engine, StateChange) == 0


@pytest.mark.parametrize(
    ("token", "notion_yaml", "missing"),
    [
        (None, NOTION_YAML, "APPLAI_NOTION_TOKEN is not set"),
        ("", NOTION_YAML, "APPLAI_NOTION_TOKEN is not set"),
        (TOKEN, None, "notion.yaml: cannot be read"),
        (
            TOKEN,
            NOTION_YAML.replace(f"database_id: {DATABASE_ID}", ""),
            "notion.yaml: refused\n  database_id: Field required",
        ),
        (
            TOKEN,
            NOTION_YAML.replace("  status: Statut\n", ""),
            "notion.yaml: refused\n  properties.status: Field required",
        ),
    ],
    ids=["no-token", "empty-token", "no-notion-yaml", "no-database-id", "no-status-property"],
)
def test_without_the_token_or_notion_yaml_the_error_names_what_is_missing(
    data_dir: Path,
    engine: Engine,
    notion: FakeNotion,
    monkeypatch: pytest.MonkeyPatch,
    token: str | None,
    notion_yaml: str | None,
    missing: str,
):
    if token is None:
        monkeypatch.delenv("APPLAI_NOTION_TOKEN")
    else:
        monkeypatch.setenv("APPLAI_NOTION_TOKEN", token)
    if notion_yaml is None:
        (data_dir / "notion.yaml").unlink()
    else:
        (data_dir / "notion.yaml").write_text(notion_yaml)

    with pytest.raises(NotionError, match=missing):
        _sync(engine, notion)

    assert notion.requests == []
    assert _offers(engine) == {}


def test_a_refused_request_names_notion_s_status_never_the_token_and_writes_nothing(
    engine: Engine, notion: FakeNotion
):
    notion.answer = (401, {"object": "error", "code": "unauthorized"})

    with pytest.raises(NotionError, match="401") as error:
        _sync(engine, notion)

    assert TOKEN not in str(error.value)
    assert _offers(engine) == {}


def _assert_private(message: str, secret: str) -> None:
    for leaked in (TOKEN, ML_ENGINEER, "ML engineer", "Verger Numérique", secret):
        assert leaked not in message


@pytest.mark.parametrize("kind", ["status", "select"])
def test_record_sent_creates_a_page_when_the_offer_url_is_absent_from_notion(
    data_dir: Path, notion: FakeNotion, kind: str
):
    notion.status_type = kind
    record_sent(data_dir, "ML engineer", "Verger Numérique", ML_ENGINEER, base_url=notion.url)
    assert notion.methods == ["POST", "POST", "GET", "POST"]
    assert [p for p, _, _ in notion.requests] == [
        f"/v1/databases/{DATABASE_ID}/query",
        f"/v1/databases/{DATABASE_ID}/query",
        f"/v1/databases/{DATABASE_ID}",
        "/v1/pages",
    ]
    _, hdrs, qbody = notion.requests[0]
    assert hdrs["Authorization"] == f"Bearer {TOKEN}" and hdrs["Notion-Version"] == "2022-06-28"
    assert "filter" not in qbody
    assert notion.requests[-1][2] == {
        "parent": {"database_id": DATABASE_ID},
        "properties": {
            "Poste": {"title": [{"text": {"content": "ML engineer"}}]},
            "Entreprise": {"rich_text": [{"text": {"content": "Verger Numérique"}}]},
            "Lien": {"url": ML_ENGINEER},
            "Statut": {kind: {"name": "Candidature envoyée"}},
        },
    }
    (data_dir / "notion.yaml").write_text(f"{NOTION_YAML}sent_status: Envoyée\n")
    other = "https://jobs.example.org/verger-numerique/data-scientist"
    record_sent(data_dir, "Data scientist", "Verger Numérique", other, base_url=notion.url)
    assert notion.requests[-1][2]["properties"]["Statut"] == {kind: {"name": "Envoyée"}}


def test_record_sent_matches_database_schema_types_when_creating_a_page(
    data_dir: Path, notion: FakeNotion
):
    notion.property_types = {
        "Entreprise": "title",
        "Poste": "rich_text",
        "Lien": "rich_text",
        "Statut": "status",
    }
    record_sent(data_dir, "ML engineer", "Verger Numérique", ML_ENGINEER, base_url=notion.url)
    assert notion.requests[-1][2] == {
        "parent": {"database_id": DATABASE_ID},
        "properties": {
            "Poste": {"rich_text": [{"text": {"content": "ML engineer"}}]},
            "Entreprise": {"title": [{"text": {"content": "Verger Numérique"}}]},
            "Lien": {"rich_text": [{"text": {"content": ML_ENGINEER}}]},
            "Statut": {"status": {"name": "Candidature envoyée"}},
        },
    }


@pytest.mark.parametrize("kind", ["status", "select"])
def test_record_sent_updates_existing_page_by_url_without_creating_a_duplicate(
    data_dir: Path, notion: FakeNotion, kind: str
):
    notion.rows = [_row(DATA_ENGINEER, "Data engineer", "Brindille Logistique", "À préparer", kind)]
    record_sent(
        data_dir, "Data engineer", "Brindille Logistique", DATA_ENGINEER, base_url=notion.url
    )
    assert notion.methods == ["POST", "PATCH"]
    assert [p for p, _, _ in notion.requests] == [
        f"/v1/databases/{DATABASE_ID}/query",
        f"/v1/pages/{PAGE_ID}",
    ]
    assert notion.requests[1][2] == {
        "properties": {"Statut": {kind: {"name": "Candidature envoyée"}}}
    }
    assert len(notion.rows) == 1


@pytest.mark.parametrize(("token", "has_yaml"), [(None, True), ("", True), (TOKEN, False)])
def test_record_sent_is_a_quiet_no_op_when_notion_is_not_configured(
    data_dir: Path,
    notion: FakeNotion,
    monkeypatch: pytest.MonkeyPatch,
    token: str | None,
    has_yaml: bool,
):
    if token is None:
        monkeypatch.delenv("APPLAI_NOTION_TOKEN")
    else:
        monkeypatch.setenv("APPLAI_NOTION_TOKEN", token)
    if not has_yaml:
        (data_dir / "notion.yaml").unlink()
    record_sent(data_dir, "ML engineer", "Verger Numérique", ML_ENGINEER, base_url=notion.url)
    assert notion.requests == []


@pytest.mark.parametrize(("where", "code"), [("query", 500), ("write", 401)])
def test_record_sent_error_names_http_status_without_leaking_secrets_or_candidate_values(
    data_dir: Path, notion: FakeNotion, where: str, code: int
):
    secret = "notion-internal-payload-do-not-leak"
    setattr(notion, "answer" if where == "query" else "write_answer", (code, {"message": secret}))
    with pytest.raises(NotionError, match=str(code)) as error:
        record_sent(data_dir, "ML engineer", "Verger Numérique", ML_ENGINEER, base_url=notion.url)
    _assert_private(str(error.value), secret)


def test_write_sent_in_background_writes_to_notion_and_keeps_sent_on_error(
    data_dir: Path, engine: Engine, notion: FakeNotion
):
    with Session(engine) as session:
        offer = Offer(user_id=1, url=ML_ENGINEER, title="ML engineer", company="Verger Numérique")
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=ApplicationState.SENT)
        session.add(application)
        session.commit()
        app_id = application.id

    secret = "secret-response-body"
    notion.write_answer = (502, {"object": "error", "message": secret})
    write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)
    with Session(engine) as session:
        assert session.get_one(Application, app_id).state == ApplicationState.SENT

    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        row = next(r for r in client.get("/api/services").json()["applai"] if r["id"] == "notion")
    assert row["state"] == "red" and "502" in (row["last_error"] or "") and row["last_error_at"]
    _assert_private(row["last_error"] or "", secret)

    notion.write_answer = None
    write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)
    status = last_write_status(data_dir)
    assert notion.requests[-1][0] == "/v1/pages" and status.last_error is None and status.last_ok_at


def test_post_sent_writes_back_to_notion_and_stays_sent_on_notion_error(
    data_dir: Path, engine: Engine, notion: FakeNotion, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("applai.watch.notion.NOTION_API", notion.url)
    urls = (
        ML_ENGINEER,
        "https://jobs.example.org/verger-numerique/analytics-engineer",
        "https://jobs.example.org/verger-numerique/data-architect",
    )
    with Session(engine) as s:
        offers = [
            Offer(user_id=1, url=u, title="ML engineer", company="Verger Numérique") for u in urls
        ]
        s.add_all(offers)
        s.flush()
        apps = [
            Application(user_id=1, offer_id=o.id, state=ApplicationState.VALIDATED) for o in offers
        ]
        s.add_all(apps)
        s.commit()
        ids = [a.id for a in apps]

    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post(f"/api/applications/{ids[0]}/sent").status_code == 204
        assert notion.requests[-1][0] == "/v1/pages"
        assert notion.requests[-1][2]["properties"]["Lien"] == {"url": ML_ENGINEER}

        notion.write_answer = (503, {"object": "error", "message": "upstream-secret"})
        assert client.post(f"/api/applications/{ids[1]}/sent").status_code == 204

        before = len(notion.requests)
        monkeypatch.delenv("APPLAI_NOTION_TOKEN")
        assert client.post(f"/api/applications/{ids[2]}/sent").status_code == 204
        assert len(notion.requests) == before
    with Session(engine) as s:
        assert [s.get_one(Application, i).state for i in ids] == [ApplicationState.SENT] * 3


def test_sent_outside_writes_back_to_notion_once_and_a_failed_write_shows_and_keeps_sent(
    data_dir: Path, engine: Engine, notion: FakeNotion, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("applai.watch.notion.NOTION_API", notion.url)
    notion.rows = []
    with Session(engine) as s:
        offer = Offer(user_id=1, url=ML_ENGINEER, title="ML engineer", company="Verger Numérique")
        s.add(offer)
        s.flush()
        application = Application(
            user_id=1, offer_id=offer.id, state=ApplicationState.CREATED,
            form_url_error="page_no_form",
        )  # fmt: skip
        s.add(application)
        s.commit()
        app_id = application.id

    secret = "upstream-secret"
    notion.write_answer = (503, {"object": "error", "message": secret})
    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post(f"/api/applications/{app_id}/sent-outside").status_code == 204
        assert [path for path, _, _ in notion.requests if path == "/v1/pages"] == ["/v1/pages"]
        row = next(r for r in client.get("/api/services").json()["applai"] if r["id"] == "notion")
        assert row["state"] == "red" and "503" in (row["last_error"] or "")
        _assert_private(row["last_error"] or "", secret)

        before = len(notion.requests)
        assert client.post(f"/api/applications/{app_id}/sent-outside").status_code == 409
        assert client.post(f"/api/applications/{app_id}/sent").status_code == 409
        assert len(notion.requests) == before
    with Session(engine) as s:
        assert s.get_one(Application, app_id).state == ApplicationState.SENT


def test_an_offer_declined_as_already_applied_writes_back_to_notion_once_and_keeps_sent_on_error(
    data_dir: Path, engine: Engine, notion: FakeNotion, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("applai.watch.notion.NOTION_API", notion.url)
    notion.rows = [_row(DATA_ENGINEER, "Data engineer", "Brindille Logistique", "À préparer")]
    with Session(engine) as s:
        offers = [
            Offer(user_id=1, url=DATA_ENGINEER, title="Data engineer",
                  company="Brindille Logistique", state="triaged"),
            Offer(user_id=1, url=ML_ENGINEER, title="ML engineer",
                  company="Verger Numérique", state="later"),
        ]  # fmt: skip
        s.add_all(offers)
        s.commit()
        ids = [o.id for o in offers]
    decline = {"decision": "not_interested", "reasons": ["already_applied"]}

    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post(f"/api/offers/{ids[0]}/decision", json=decline).status_code == 201
        writes = [(m, p) for m, (p, _, _) in zip(notion.methods, notion.requests, strict=True)]
        assert writes[-1] == ("PATCH", f"/v1/pages/{PAGE_ID}")
        assert [m for m, _ in writes].count("PATCH") == 1 and len(notion.rows) == 1

        secret = "upstream-secret"
        notion.write_answer = (503, {"object": "error", "message": secret})
        assert client.post(f"/api/offers/{ids[1]}/decision", json=decline).status_code == 201
        assert [p for p, _, _ in notion.requests].count("/v1/pages") == 1
        row = next(r for r in client.get("/api/services").json()["applai"] if r["id"] == "notion")
        assert row["state"] == "red" and "503" in (row["last_error"] or "")
        _assert_private(row["last_error"] or "", secret)

        before = len(notion.requests)
        assert client.post(f"/api/offers/{ids[1]}/decision", json=decline).status_code == 409
        assert len(notion.requests) == before
    with Session(engine) as s:
        states = s.scalars(select(Application.state).order_by(Application.offer_id)).all()
        assert states == [ApplicationState.SENT] * 2


def test_sent_date_configured_sets_date_on_created_row_and_absent_writes_none(
    data_dir: Path, notion: FakeNotion
):
    notion.rows.clear()
    day = date(2026, 11, 28)
    record_sent(
        data_dir, "ML engineer", "Verger Numérique", ML_ENGINEER, sent_on=day, base_url=notion.url
    )
    assert "Date" not in notion.requests[-1][2]["properties"]

    (data_dir / "notion.yaml").write_text(f"{NOTION_YAML}  sent_date: Date\n")
    other = "https://jobs.example.org/verger-numerique/data-scientist"
    record_sent(
        data_dir, "Data scientist", "Verger Numérique", other, sent_on=day, base_url=notion.url
    )
    assert notion.requests[-1][2]["properties"]["Date"] == {"date": {"start": "2026-11-28"}}


def test_existing_row_without_date_gets_it_and_existing_row_with_date_keeps_it(
    data_dir: Path, notion: FakeNotion
):
    (data_dir / "notion.yaml").write_text(f"{NOTION_YAML}  sent_date: Date\n")
    other_id = "22222222-2222-4222-8222-222222222222"
    notion.rows = [
        _row(DATA_ENGINEER, "Data engineer", "Brindille Logistique", "À préparer", sent_date=""),
        _row(
            ANALYST,
            "Analyste données",
            "Atelier Casoar",
            "À préparer",
            page_id=other_id,
            sent_date="2026-11-10",
        ),
    ]
    day = date(2026, 11, 28)

    record_sent(
        data_dir,
        "Data engineer",
        "Brindille Logistique",
        DATA_ENGINEER,
        sent_on=day,
        base_url=notion.url,
    )
    assert notion.requests[-1][0] == f"/v1/pages/{PAGE_ID}"
    assert notion.requests[-1][2]["properties"] == {
        "Statut": {"status": {"name": "Candidature envoyée"}},
        "Date": {"date": {"start": "2026-11-28"}},
    }

    record_sent(
        data_dir, "Analyste données", "Atelier Casoar", ANALYST, sent_on=day, base_url=notion.url
    )
    assert notion.requests[-1][0] == f"/v1/pages/{other_id}"
    assert notion.requests[-1][2]["properties"] == {
        "Statut": {"status": {"name": "Candidature envoyée"}}
    }
    assert notion.rows[1]["properties"]["Date"] == {"type": "date", "date": {"start": "2026-11-10"}}


def test_offer_with_logo_sets_page_icon_and_without_logo_writes_none(
    data_dir: Path, engine: Engine, notion: FakeNotion
):
    notion.rows.clear()
    (data_dir / "logos").mkdir()
    logo_bytes = b"\x89PNG\r\n\x1a\nfictional-logo"
    (data_dir / "logos" / "verger-numerique.png").write_bytes(logo_bytes)
    with Session(engine) as s:
        with_logo = Offer(
            user_id=1,
            url=ML_ENGINEER,
            title="ML engineer",
            company="Verger Numérique",
            logo="verger-numerique.png",
        )
        no_logo = Offer(user_id=1, url=ANALYST, title="Analyste données", company="Atelier Casoar")
        s.add_all([with_logo, no_logo])
        s.flush()
        apps = [
            Application(user_id=1, offer_id=with_logo.id, state=ApplicationState.SENT),
            Application(user_id=1, offer_id=no_logo.id, state=ApplicationState.SENT),
        ]
        s.add_all(apps)
        s.commit()
        ids = [a.id for a in apps]

    write_sent_in_background(engine, data_dir, ids[0], base_url=notion.url)
    assert notion.rows[0]["icon"] == {"type": "file_upload", "file_upload": {"id": "fu-1"}}
    assert logo_bytes in notion.uploads["fu-1"]

    write_sent_in_background(engine, data_dir, ids[1], base_url=notion.url)
    assert "icon" not in notion.rows[1] and len(notion.rows) == 2


def test_ico_logo_is_uploaded_as_microsoft_icon_and_other_types_keep_theirs(
    data_dir: Path, engine: Engine, notion: FakeNotion
):
    notion.rows.clear()
    (data_dir / "logos").mkdir()
    (data_dir / "logos" / "verger-numerique.ico").write_bytes(b"\x00\x00\x01\x00fictional-ico")
    (data_dir / "logos" / "atelier-casoar.png").write_bytes(b"\x89PNG\r\n\x1a\nfictional")
    with Session(engine) as s:
        ico = Offer(
            user_id=1,
            url=ML_ENGINEER,
            title="ML engineer",
            company="Verger Numérique",
            logo="verger-numerique.ico",
        )
        png = Offer(
            user_id=1,
            url=ANALYST,
            title="Analyste données",
            company="Atelier Casoar",
            logo="atelier-casoar.png",
        )
        s.add_all([ico, png])
        s.flush()
        apps = [
            Application(user_id=1, offer_id=ico.id, state=ApplicationState.SENT),
            Application(user_id=1, offer_id=png.id, state=ApplicationState.SENT),
        ]
        s.add_all(apps)
        s.commit()
        ids = [a.id for a in apps]

    for app_id in ids:
        write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)

    created = [b["content_type"] for p, _, b in notion.requests if p == "/v1/file_uploads"]
    assert created == ["image/vnd.microsoft.icon", "image/png"]
    assert b"Content-Type: image/vnd.microsoft.icon" in notion.uploads["fu-1"]
    assert [r["icon"] for r in notion.rows] == [
        {"type": "file_upload", "file_upload": {"id": "fu-1"}},
        {"type": "file_upload", "file_upload": {"id": "fu-2"}},
    ]


def test_offer_without_logo_takes_its_companys_logo_file(
    data_dir: Path, engine: Engine, notion: FakeNotion
):
    notion.rows.clear()
    (data_dir / "logos").mkdir()
    logo_bytes = b"\x89PNG\r\n\x1a\nfictional-logo"
    (data_dir / "logos" / "verger-numerique.png").write_bytes(logo_bytes)
    with Session(engine) as s:
        offer = Offer(user_id=1, url=ML_ENGINEER, title="ML engineer", company="Verger Numérique")
        s.add(offer)
        s.flush()
        app = Application(user_id=1, offer_id=offer.id, state=ApplicationState.SENT)
        s.add(app)
        s.commit()
        app_id = app.id

    write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)
    assert notion.rows[0]["icon"] == {"type": "file_upload", "file_upload": {"id": "fu-1"}}
    assert logo_bytes in notion.uploads["fu-1"]


def test_linkedin_alert_url_updates_existing_row_with_canonical_url(
    data_dir: Path, notion: FakeNotion
):
    other_id = "22222222-2222-4222-8222-222222222222"
    notion.rows = [
        _row(
            "https://www.linkedin.com/jobs/view/1234/",
            "Autre poste",
            "Atelier Casoar",
            "À préparer",
            page_id=other_id,
        ),
        _row(
            "https://www.linkedin.com/jobs/view/123/",
            "Data engineer",
            "Brindille Logistique",
            "À préparer",
        ),
    ]
    record_sent(
        data_dir,
        "Data engineer",
        "Brindille Logistique",
        "https://www.linkedin.com/comm/jobs/view/123/?trk=x",
        base_url=notion.url,
    )
    assert len(notion.rows) == 2 and notion.methods[-1] == "PATCH"
    assert notion.requests[-1][0] == f"/v1/pages/{PAGE_ID}"


def test_logo_upload_failure_still_writes_row_without_icon_and_records_status_without_filename(
    data_dir: Path, engine: Engine, notion: FakeNotion
):
    notion.rows.clear()
    (data_dir / "logos").mkdir()
    filename = "verger-numerique-logo.png"
    (data_dir / "logos" / filename).write_bytes(b"\x89PNG\r\n\x1a\nfictional")
    with Session(engine) as s:
        offer = Offer(
            user_id=1,
            url=ML_ENGINEER,
            title="ML engineer",
            company="Verger Numérique",
            logo=filename,
        )
        s.add(offer)
        s.flush()
        application = Application(user_id=1, offer_id=offer.id, state=ApplicationState.SENT)
        s.add(application)
        s.commit()
        app_id = application.id

    notion.upload_answer = (500, {"object": "error", "message": "internal-secret"})
    write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)

    assert len(notion.rows) == 1 and "icon" not in notion.rows[0]
    status = last_write_status(data_dir)
    assert status.last_error is not None and "500" in status.last_error
    assert filename not in status.last_error and "internal-secret" not in status.last_error


def test_same_company_and_role_with_different_url_updates_existing_row(
    data_dir: Path, notion: FakeNotion
):
    notion.rows = [
        _row(
            "https://careers.brightlake.example.org/data-engineer",
            "Data Engineer (H/F)",
            "Brightlake",
            "À préparer",
        )
    ]
    record_sent(
        data_dir,
        "Data Engineer",
        "Brightlake SAS",
        "https://board.example.org/jobs/brightlake-data-engineer",
        base_url=notion.url,
    )
    assert len(notion.rows) == 1
    assert notion.methods[-1] == "PATCH"
    assert notion.requests[-1][0] == f"/v1/pages/{PAGE_ID}"
    assert notion.requests[-1][2]["properties"]["Statut"] == {
        "status": {"name": "Candidature envoyée"}
    }


def test_parenthetical_client_company_name_matches_existing_row(data_dir: Path, notion: FakeNotion):
    notion.rows = [
        _row(
            "https://careers.nordwind.example.org/data-engineer",
            "Data Engineer",
            "Nordwind Conseil (client : Brightlake)",
            "À préparer",
        )
    ]
    record_sent(
        data_dir,
        "Data Engineer",
        "Brightlake",
        "https://board.example.org/jobs/brightlake-de",
        base_url=notion.url,
    )
    assert len(notion.rows) == 1
    assert notion.methods[-1] == "PATCH"
    assert notion.requests[-1][0] == f"/v1/pages/{PAGE_ID}"


def test_different_role_at_same_company_creates_new_row_and_leaves_existing_untouched(
    data_dir: Path, notion: FakeNotion
):
    notion.rows = [
        _row(
            "https://careers.brightlake.example.org/data-analyst",
            "Data Analyst",
            "Brightlake",
            "À préparer",
        )
    ]
    record_sent(
        data_dir,
        "Data Engineer",
        "Brightlake",
        "https://board.example.org/jobs/brightlake-de",
        base_url=notion.url,
    )
    assert len(notion.rows) == 2
    assert "PATCH" not in notion.methods
    assert notion.requests[-1][0] == "/v1/pages"
    assert notion.rows[0]["properties"]["Statut"] == {
        "type": "status",
        "status": {"name": "À préparer"},
    }


def test_several_matching_rows_write_nothing_and_retry_after_archive_updates_once(
    data_dir: Path, engine: Engine, notion: FakeNotion
):
    second_id = "22222222-2222-4222-8222-222222222222"
    notion.rows = [
        _row(
            "https://careers.brightlake.example.org/de-1",
            "Data Engineer (H/F)",
            "Brightlake",
            "À préparer",
            page_id=PAGE_ID,
        ),
        _row(
            "https://careers.brightlake.example.org/de-2",
            "Data Engineer Senior",
            "Brightlake SAS",
            "À préparer",
            page_id=second_id,
        ),
    ]
    with Session(engine) as s:
        offer = Offer(
            user_id=1,
            url="https://board.example.org/jobs/brightlake-de",
            title="Data Engineer",
            company="Brightlake",
        )
        s.add(offer)
        s.flush()
        application = Application(user_id=1, offer_id=offer.id, state=ApplicationState.SENT)
        s.add(application)
        s.commit()
        app_id = application.id

    write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)

    assert "PATCH" not in notion.methods
    assert "/v1/pages" not in [p for p, _, _ in notion.requests]
    assert len(notion.rows) == 2
    status = last_write_status(data_dir)
    assert status.last_error is not None
    assert "several Notion rows match this offer" in status.last_error
    assert "Brightlake" not in status.last_error
    assert "Data Engineer" not in status.last_error
    with Session(engine) as s:
        assert s.get_one(Application, app_id).state == ApplicationState.SENT

    # Owner archives one of the duplicate rows in Notion.
    notion.rows.pop(0)
    write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)

    assert notion.methods.count("PATCH") == 1
    assert notion.requests[-1][0] == f"/v1/pages/{second_id}"
    assert len(notion.rows) == 1
    status = last_write_status(data_dir)
    assert status.last_error is None and status.last_ok_at is not None


def test_keep_statuses_preserves_matched_row_status_while_updating_rest(
    data_dir: Path, notion: FakeNotion
):
    (data_dir / "notion.yaml").write_text(
        f"{NOTION_YAML}  sent_date: Date\nkeep_statuses:\n  - Refusée\n  - Entretien\n"
    )
    notion.rows = [
        _row(DATA_ENGINEER, "Data Engineer", "Brightlake", "Entretien", sent_date=""),
    ]
    day = date(2026, 11, 28)
    record_sent(
        data_dir, "Data Engineer", "Brightlake", DATA_ENGINEER, sent_on=day, base_url=notion.url
    )
    assert notion.methods[-1] == "PATCH"
    assert notion.requests[-1][2]["properties"] == {"Date": {"date": {"start": "2026-11-28"}}}
    assert notion.rows[0]["properties"]["Statut"] == {
        "type": "status",
        "status": {"name": "Entretien"},
    }

    # Without keep_statuses in the config, the status changes as today.
    (data_dir / "notion.yaml").write_text(f"{NOTION_YAML}  sent_date: Date\n")
    record_sent(
        data_dir, "Data Engineer", "Brightlake", DATA_ENGINEER, sent_on=day, base_url=notion.url
    )
    assert notion.requests[-1][2]["properties"]["Statut"] == {
        "status": {"name": "Candidature envoyée"}
    }


def test_second_page_query_failure_writes_nothing_and_retry_updates_once(
    data_dir: Path, engine: Engine, notion: FakeNotion
):
    second_id = "22222222-2222-4222-8222-222222222222"
    notion.rows = [
        _row(ANALYST, "Analyste données", "Atelier Casoar", "Entretien", page_id=PAGE_ID),
        _row(
            "https://careers.brightlake.example.org/de",
            "Data Engineer",
            "Brightlake",
            "À préparer",
            page_id=second_id,
        ),
    ]
    with Session(engine) as s:
        offer = Offer(
            user_id=1,
            url="https://board.example.org/jobs/brightlake-de",
            title="Data Engineer",
            company="Brightlake",
        )
        s.add(offer)
        s.flush()
        application = Application(user_id=1, offer_id=offer.id, state=ApplicationState.SENT)
        s.add(application)
        s.commit()
        app_id = application.id

    notion.cursor_answers["1"] = (500, {"object": "error", "message": "upstream-secret"})
    write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)

    assert len(notion.rows) == 2
    assert "PATCH" not in notion.methods
    assert "/v1/pages" not in [p for p, _, _ in notion.requests]
    status = last_write_status(data_dir)
    assert status.last_error is not None and "500" in status.last_error
    assert "upstream-secret" not in status.last_error
    assert "Brightlake" not in status.last_error
    with Session(engine) as s:
        assert s.get_one(Application, app_id).state == ApplicationState.SENT

    notion.cursor_answers.clear()
    write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)

    assert len(notion.rows) == 2
    assert notion.methods.count("PATCH") == 1
    assert notion.requests[-1][0] == f"/v1/pages/{second_id}"
    status = last_write_status(data_dir)
    assert status.last_error is None and status.last_ok_at is not None


def _sent_application(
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


def test_the_written_title_has_no_gender_marker_but_the_row_is_still_matched_by_it(
    data_dir: Path, engine: Engine, notion: FakeNotion
):
    notion.rows.clear()
    offers = (
        ("Data Engineer (H/F)", DATA_ENGINEER, "Brindille"),
        ("Chargé(e) de projet F/H", ANALYST, "Casoar"),
        ("Data/ML Engineer", ML_ENGINEER, "Verger"),
    )
    for title, url, company in offers:
        app_id = _sent_application(engine, title, url, company=company)
        write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)
    titles = [row["properties"]["Poste"]["title"][0]["text"]["content"] for row in notion.rows]
    assert titles == ["Data Engineer", "Chargé de projet", "Data/ML Engineer"]

    # The row exists under its marked title: the offer is found by it, not duplicated.
    notion.rows = [_row(ML_ENGINEER, "Data/ML Engineer (H/F)", "Brindille", "À faire")]
    other = "https://board.example.org/jobs/ml"
    app_id = _sent_application(engine, "Data/ML Engineer (H/F)", other)
    write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)
    assert len(notion.rows) == 1 and notion.methods[-1] == "PATCH"


def test_cover_letter_property_is_checked_when_a_letter_was_attached_and_unchecked_otherwise(
    data_dir: Path, engine: Engine, notion: FakeNotion
):
    (data_dir / "notion.yaml").write_text(f"{NOTION_YAML}  cover_letter: Lettre\n")
    notion.rows.clear()
    cases = [
        (True, DATA_ENGINEER, "Brindille"),
        (False, ANALYST, "Casoar"),
        (None, ML_ENGINEER, "V"),
    ]
    for letter, url, company in cases:
        app_id = _sent_application(engine, "Data Engineer", url, letter=letter, company=company)
        write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)
    boxes = [row["properties"]["Lettre"]["checkbox"] for row in notion.rows]
    assert boxes == [True, False, False]


def test_without_cover_letter_configured_the_request_holds_no_such_property(
    data_dir: Path, engine: Engine, notion: FakeNotion
):
    notion.rows.clear()
    app_id = _sent_application(engine, "Data Engineer", DATA_ENGINEER, letter=True)
    write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)
    assert set(notion.requests[-1][2]["properties"]) == {"Poste", "Entreprise", "Lien", "Statut"}


def test_a_notion_500_keeps_the_application_sent_and_the_retries_leave_one_row(
    data_dir: Path, engine: Engine, notion: FakeNotion
):
    (data_dir / "notion.yaml").write_text(f"{NOTION_YAML}  cover_letter: Lettre\n")
    notion.rows.clear()
    app_id = _sent_application(engine, "Data Engineer (H/F)", DATA_ENGINEER, letter=True)
    notion.write_answer = (500, {"object": "error", "message": "upstream-secret"})
    write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)

    status = last_write_status(data_dir)
    assert status.last_error is not None and "500" in status.last_error
    assert "upstream-secret" not in status.last_error and notion.rows == []
    with Session(engine) as session:
        assert session.get_one(Application, app_id).state == ApplicationState.SENT

    notion.write_answer = None
    for _ in range(2):  # the second retry finds the row the first created and updates it
        write_sent_in_background(engine, data_dir, app_id, base_url=notion.url)
    assert len(notion.rows) == 1
    assert notion.rows[0]["properties"]["Poste"]["title"][0]["text"]["content"] == "Data Engineer"
    assert notion.methods.count("PATCH") == 1 and last_write_status(data_dir).last_error is None
