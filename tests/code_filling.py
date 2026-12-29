"""What the code-fill tests share (ADR 0019): the Northwind form on Lever, the app the extension
posts to, the helpers that start, post, report and read back a copilot application, and the
drafted answers of its plan."""

import json
import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from chrome_reading import EXTENSION, chrome_app, get_application
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, Backend, FakeBackend, Usage
from applai.models import StateChange

TAB, OTHER_TAB = 812, 900
NOON = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
URL = "https://jobs.lever.co/northwind/7c1e-data-engineer"  # its own form
POSTING = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Data engineer",
    "description": "<p>Northwind relie les entrepôts.</p>",
    "hiringOrganization": {"@type": "Organization", "name": "Northwind"},
}
PAGE = f'<script type="application/ld+json">{json.dumps(POSTING)}</script><p>Northwind</p>'


def read_field(label: str, kind: str) -> dict[str, Any]:
    return {"label": label, "type": kind, "required": True, "options": [], "section": None}


FORM = [
    read_field("Prénom", "text"),
    read_field("Nom", "text"),
    read_field("E-mail", "email"),
    read_field("Téléphone", "phone"),
    read_field("CV", "file"),
    read_field("Pourquoi Northwind ?", "textarea"),
]
IDENTITY = [
    (0, "Prénom", "Jeanne"),
    (1, "Nom", "Dupont"),
    (2, "E-mail", "jeanne.dupont@example.org"),
    (3, "Téléphone", "+33 6 00 00 00 00"),
]
NO_FORM = [read_field("Recevoir les offres par e-mail", "email")]  # an offer's page: no file field


@pytest.fixture
def engine(scanned_engine: Engine, tmp_path: Path) -> Engine:
    """The demo profile with a fixed CV, which a plan attaches."""
    write_profile_without_cv_sources(tmp_path)
    with (tmp_path / "profile.yaml").open("a", encoding="utf-8") as profile:
        profile.write("\ncv: cv/jeanne-dupont.pdf\n")
    (tmp_path / "cv").mkdir()
    (tmp_path / "cv" / "jeanne-dupont.pdf").write_bytes(b"%PDF-1.4 fictional CV of Jeanne Dupont")
    return scanned_engine


def code_fill_client(tmp_path: Path, backend: Backend) -> TestClient:
    return TestClient(
        chrome_app(tmp_path, backend, clock=lambda: NOON), base_url="http://127.0.0.1"
    )


def start_code_fill(client: TestClient, code_fill: bool | None = True) -> int:
    """Start copilot on Northwind, with the start's code_fill, or without it when None."""
    body = {"url": URL, "html": PAGE, "tab_id": TAB, "language": "fr", "photo": "auto"}
    flag = {} if code_fill is None else {"code_fill": code_fill}
    started = client.post("/api/browser/copilot", json=body | flag, headers=EXTENSION)
    assert started.status_code == 202, started.text
    return started.json()["application_id"]


def post_form(
    client: TestClient, aid: int, fields: list[dict[str, Any]] = FORM, tab: int = TAB, **read: Any
) -> Any:
    body = {"tab_id": tab, "url": URL, "fields": fields, "send": True, "google_sign_in": False}
    return client.post(f"/api/browser/code-fills/{aid}", json=body | read, headers=EXTENSION)


def fill_actions(answer: Any) -> list[tuple[int, str, str | list[str]]]:
    assert answer.status_code == 200, answer.text
    return [(a["field"], a["label"], a["value"]) for a in answer.json()["actions"]]


def state_moves(engine: Engine, aid: int) -> list[tuple[str | None, str, str]]:
    with Session(engine) as session:
        rows = session.execute(
            select(StateChange.from_state, StateChange.to_state, StateChange.actor)
            .where(StateChange.application_id == aid)
            .order_by(StateChange.id)
        )
        return [(row.from_state, row.to_state, row.actor) for row in rows]


def agent_names(backend: FakeBackend) -> list[str]:
    return [spec.name for spec in backend.specs]


def overlapping_calls(client: TestClient, *calls: Callable[[], Any], nth: int = 1) -> list[Any]:
    """Run calls at once, each pausing at its nth read of an application until the others
    have read theirs: a call that reads only after another's commit goes on after 1 s."""
    met, reads = threading.Barrier(len(calls), timeout=1), Counter[int]()

    def reading(_: Any, __: Any, statement: str, *___: Any) -> None:
        if not statement.startswith("SELECT applications."):
            return
        reads[threading.get_ident()] += 1
        if reads[threading.get_ident()] == nth:
            with suppress(threading.BrokenBarrierError):  # it read after another's commit
                met.wait()

    engine = client.app.state.engine  # type: ignore[attr-defined]
    event.listen(engine, "before_cursor_execute", reading)
    try:
        with ThreadPoolExecutor(len(calls)) as pool:
            return [future.result(30) for future in [pool.submit(call) for call in calls]]
    finally:
        event.remove(engine, "before_cursor_execute", reading)


def report_fills(client: TestClient, aid: int, outcomes: dict[int, str], tab: int = TAB) -> Any:
    actions = [{"field": field, "outcome": outcome} for field, outcome in outcomes.items()]
    body = {"tab_id": tab, "actions": actions}
    return client.post(f"/api/browser/code-fills/{aid}/filled", json=body, headers=EXTENSION)


# Round two: the plan, once Drafting and Filling end. Fields 5 and 6 are questions, 4 the CV.
WHEN = read_field("Quel projet vous a le plus appris ?", "textarea")
PLANNED = [*FORM, WHEN]
WHY_TEXT = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
WHEN_TEXT = "La prévision des délais de livraison m'a appris à mesurer avant de construire."
IDENTITY_HELD = {0: "held", 1: "held", 2: "held", 3: "held"}
ALL_HELD = IDENTITY_HELD | {4: "held", 5: "held", 6: "held"}
FILLED = ("answers_checked", "filled", "filling")


def drafted_answers() -> list[AgentResult]:
    """Drafting's run, answering both questions, then its judge's."""
    answers = {
        str(i): [{"text": text, "facts": ["F3"]}] for i, text in [(5, WHY_TEXT), (6, WHEN_TEXT)]
    }
    judged = {"verdicts": [{"supported": True, "reason": None}] * 2}
    return [
        AgentResult(output={"answers": answers}, usage=Usage(model="claude-opus-5-5")),
        AgentResult(output=judged, usage=Usage(model="claude-haiku-5-5")),
    ]


def planned_application(
    client: TestClient, engine: Engine, fields: list[dict[str, Any]] = PLANNED
) -> int:
    """Northwind's form read by code, drafted, its answers gate passed by copilot, planned."""
    aid = start_code_fill(client)
    assert fill_actions(post_form(client, aid, fields)) == IDENTITY  # Drafting and the plan follow
    application = get_application(engine, aid)
    planned = (application.state, application.draft_error, application.fill_error)
    assert planned == ("answers_checked", None, None)
    return aid


def filler_inputs(backend: FakeBackend) -> list[dict[str, Any]]:
    return [json.loads(spec.input) for spec in backend.specs if spec.name == "form_filler"]


def read_locks(client: TestClient) -> None:
    assert client.get("/api/browser/locks", headers=EXTENSION).status_code == 200
