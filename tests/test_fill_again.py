"""Fill again: the candidate closed a filled form's tab, and the extension fills the form in a new
tab with the same fill plan. Nothing is sent; a form filled again is reviewed and checked again
(ADR 0003)."""

import base64
from collections import deque
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, AgentSpec, FailureKind, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import Application, Offer, StateChange
from applai.review_form import REVIEW_MODEL
from applai.scan import Watch

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
FORM = "https://jobs.lever.co/pivoine/1/apply"
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
FIELDS: list[dict[str, Any]] = [{"label": "Prénom", "type": "text", "required": True}]
PLAN = [{"field": 0, "label": "Prénom", "kind": "fill", "value": "Jeanne"}]
SERVED = {"url": FORM, "actions": PLAN, "labels": ["Prénom"], "sections": [None], "again": True}
FIRST = [{"field": 0, "value": "Jeanne", "file": None, "unfilled": None}]
OLD_PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16
NEW_PNG = b"\x89PNG\r\n\x1a\n" + b"\1" * 16
OLD = [{"severity": "warning", "field": "Prénom", "message": "Vu il y a quatre jours."}]
NEW = {"severity": "blocking", "field": "Prénom", "message": "Le nom est tronqué."}
SHOT = base64.b64encode(NEW_PNG).decode()
REFILLED = {"fields": [{"field": 0, "value": "Jeanne D."}], "screenshot": SHOT}


class _ScriptedBackend:
    """Review's model calls: each item is a result, or the error it raises."""

    def __init__(self, items: list[AgentResult | Exception]) -> None:
        self._items: deque[AgentResult | Exception] = deque(items)
        self.specs: list[AgentSpec] = []

    def run(self, spec: AgentSpec) -> AgentResult:
        self.specs.append(spec)
        item = self._items.popleft()
        if isinstance(item, Exception):
            raise item
        return item


def _found(*problems: dict[str, str]) -> AgentResult:
    usage = Usage(model=REVIEW_MODEL, duration_ms=120, input_tokens=400, output_tokens=60)
    return AgentResult(output={"problems": list(problems)}, usage=usage)


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_profile_without_cv_sources(tmp_path)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    eng = open_database(data_dir)
    yield eng
    eng.dispose()


@pytest.fixture
def client(data_dir: Path, engine: Engine) -> Iterator[TestClient]:
    app = create_app(data_dir, frontend_dir=data_dir / "none", clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client


def _watching(data_dir: Path, backend: _ScriptedBackend) -> TestClient:
    """The app with the watch on: a fill posted back is reviewed with the scripted backend."""
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)
    return TestClient(app, base_url="http://127.0.0.1")


def _app(engine: Engine, data_dir: Path, state: str, user_id: int = 1, **more: Any) -> int:
    """A fictional Pivoine Analytics application, filled once with its screenshot: its id."""
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=user_id,
            url=f"https://jobs.example.org/pivoine/{uuid4()}",
            title="Data engineer",
            company="Pivoine Analytics",
            state="accepted",
        )
        session.add(offer)
        session.flush()
        app = Application(
            user_id=user_id,
            offer_id=offer.id,
            state=state,
            form_url=FORM,
            form_fields=FIELDS,
            filled_fields=FIRST,
            **({"fill_plan": PLAN} | more),
        )
        session.add(app)
        session.flush()
        app_id = app.id
    directory = data_dir / "applications" / str(app_id)
    directory.mkdir(parents=True)
    (directory / "filled.png").write_bytes(OLD_PNG)
    return app_id  # fmt: skip


def _get(engine: Engine, app_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, app_id)


def _changes(engine: Engine, app_id: int) -> list[StateChange]:
    with Session(engine) as session:
        changes = select(StateChange).where(StateChange.application_id == app_id)
        return list(session.scalars(changes))


def test_fill_again_lists_a_filled_application_with_its_plan_and_refuses_other_states(
    data_dir: Path, engine: Engine, client: TestClient
):
    asked = {s: _app(engine, data_dir, s) for s in ("filled", "reviewed", "form_checked",
                                                    "validated")}  # fmt: skip
    refused = [_app(engine, data_dir, s) for s in ("answers_checked", "drafted", "sent",
                                                  "dropped")]  # fmt: skip
    no_plan = _app(engine, data_dir, "validated", fill_plan=None)
    foreign = _app(engine, data_dir, "validated", user_id=2)

    answers = {s: client.post(f"/api/applications/{i}/fill-again") for s, i in asked.items()}
    conflicts = [client.post(f"/api/applications/{i}/fill-again") for i in [*refused, no_plan]]
    missing = client.post(f"/api/applications/{foreign}/fill-again")
    listed = [
        fill
        for fill in client.get("/api/browser/fills", headers=EXTENSION).json()
        if fill["application_id"] != refused[0]
    ]  # answers_checked: its first fill

    assert {s: r.status_code for s, r in answers.items()} == dict.fromkeys(asked, 204)
    assert [r.status_code for r in conflicts] == [409] * 5
    assert missing.status_code == 404
    assert listed == [{"application_id": i, **SERVED} for i in asked.values()]
    for state, app_id in asked.items():
        assert client.get(f"/api/applications/{app_id}/review").json()["fill_again"] is True
        assert _get(engine, app_id).state == state
    foreign_origin = {"Origin": "https://evil.example"}
    assert client.post(f"/api/applications/{refused[0]}/fill-again",
                       headers=foreign_origin).status_code == 403  # fmt: skip


def test_the_fill_posted_back_moves_back_to_reviewed_sends_nothing_and_clears_authorization(
    data_dir: Path, engine: Engine, client: TestClient
):
    app_id = _app(engine, data_dir, "validated")
    assert client.post(f"/api/applications/{app_id}/authorize-send").status_code == 204
    assert client.get("/api/browser/sends", headers=EXTENSION).json() != []

    assert client.post(f"/api/applications/{app_id}/fill-again").status_code == 204
    assert _get(engine, app_id).send_authorized_at is None
    assert client.get("/api/browser/sends", headers=EXTENSION).json() == []
    # The candidate authorizes again on the new tab, once it is filled.
    assert client.post(f"/api/applications/{app_id}/authorize-send").status_code == 409

    refilled = REFILLED
    posted = client.post(f"/api/browser/fills/{app_id}", json=refilled, headers=EXTENSION)
    again = client.post(f"/api/browser/fills/{app_id}", json=refilled, headers=EXTENSION)

    assert (posted.status_code, again.status_code) == (204, 409)
    app = _get(engine, app_id)
    assert (app.state, app.send_authorized_at, app.fill_error) == ("reviewed", None, None)
    assert app.filled_fields == [{"field": 0, "value": "Jeanne D.", "file": None, "unfilled": None}]
    assert (data_dir / "applications" / str(app_id) / "filled.png").read_bytes() == NEW_PNG
    moved = [(c.from_state, c.to_state, c.actor) for c in _changes(engine, app_id)]
    assert moved == [("validated", "reviewed", "filling")]
    assert client.get("/api/browser/fills", headers=EXTENSION).json() == []
    assert client.get("/api/browser/sends", headers=EXTENSION).json() == []
    review = client.get(f"/api/applications/{app_id}/review").json()
    assert (review["state"], review["fill_again"], review["send_authorized"]) == (
        "reviewed", False, False,
    )  # fmt: skip
    # Nothing is sent from a form nobody checked: the gates come first again (ADR 0003).
    assert client.post(f"/api/applications/{app_id}/authorize-send").status_code == 409
    assert client.post(f"/api/applications/{app_id}/sent").status_code == 409


def test_a_failed_fill_again_is_shown_keeps_the_state_and_a_second_ask_lists_it_once(
    data_dir: Path, engine: Engine, client: TestClient
):
    app_id = _app(engine, data_dir, "reviewed")
    assert client.post(f"/api/applications/{app_id}/fill-again").status_code == 204

    failed = client.post(f"/api/browser/fills/{app_id}/failure", json={"reason": "not_loaded"},
                         headers=EXTENSION)  # fmt: skip

    assert failed.status_code == 204
    review = client.get(f"/api/applications/{app_id}/review").json()
    assert (review["state"], review["fill_error"], review["fill_again"]) == (
        "reviewed", "fill_again_not_loaded", False,
    )  # fmt: skip
    app = _get(engine, app_id)
    assert app.filled_fields == FIRST
    assert (data_dir / "applications" / str(app_id) / "filled.png").read_bytes() == OLD_PNG
    assert client.get("/api/browser/fills", headers=EXTENSION).json() == []
    assert _changes(engine, app_id) == []

    for _ in range(2):  # the candidate clicks twice
        assert client.post(f"/api/applications/{app_id}/fill-again").status_code == 204
    listed = client.get("/api/browser/fills", headers=EXTENSION).json()
    assert listed == [{"application_id": app_id, **SERVED}]
    assert client.get(f"/api/applications/{app_id}/review").json()["fill_error"] is None
    assert client.post(f"/api/browser/fills/{app_id}", json=REFILLED,
                       headers=EXTENSION).status_code == 204  # fmt: skip
    assert client.get("/api/browser/fills", headers=EXTENSION).json() == []
    assert _get(engine, app_id).state == "reviewed"


def test_a_fill_again_at_a_sign_in_page_waits_for_the_extension_to_report_the_candidate_signed_in(
    data_dir: Path, engine: Engine, client: TestClient
):
    app_id = _app(engine, data_dir, "reviewed")
    assert client.post(f"/api/applications/{app_id}/fill-again").status_code == 204

    failed = client.post(f"/api/browser/fills/{app_id}/failure",
                         json={"reason": "sign_in_needed"}, headers=EXTENSION)  # fmt: skip
    waiting = client.get("/api/browser/fills", headers=EXTENSION).json()
    review = client.get(f"/api/applications/{app_id}/review").json()
    resumed = client.post(f"/api/browser/signed-in/{app_id}", headers=EXTENSION)
    listed = client.get("/api/browser/fills", headers=EXTENSION).json()

    assert (failed.status_code, waiting) == (204, [])  # no tab opened every minute
    assert (review["fill_error"], review["fill_again"]) == ("fill_again_sign_in_needed", False)
    assert resumed.status_code == 204
    assert listed == [{"application_id": app_id, **SERVED}]
    assert client.post(f"/api/browser/fills/{app_id}", json=REFILLED,
                       headers=EXTENSION).status_code == 204  # fmt: skip
    assert client.post(f"/api/browser/signed-in/{app_id}", headers=EXTENSION).status_code == 204
    assert client.get("/api/browser/fills", headers=EXTENSION).json() == []
    app = _get(engine, app_id)
    assert (app.state, app.fill_error, app.send_authorized_at) == ("reviewed", None, None)
    assert _changes(engine, app_id) == []


def test_a_fill_again_posted_without_a_screenshot_is_refused_shown_and_a_new_ask_is_safe(
    data_dir: Path, engine: Engine, client: TestClient
):
    app_id = _app(engine, data_dir, "validated", review_problems=OLD)
    assert client.post(f"/api/applications/{app_id}/fill-again").status_code == 204
    no_shot = {"fields": [{"field": 0, "value": "Jeanne D."}]}

    refused = client.post(f"/api/browser/fills/{app_id}", json=no_shot, headers=EXTENSION)

    assert refused.status_code == 422
    app = _get(engine, app_id)
    assert (app.state, app.review_problems, app.filled_fields) == ("validated", OLD, FIRST)
    assert (data_dir / "applications" / str(app_id) / "filled.png").read_bytes() == OLD_PNG
    assert _changes(engine, app_id) == []  # not moved to reviewed
    review = client.get(f"/api/applications/{app_id}/review").json()
    assert (review["fill_error"], review["fill_again"]) == ("fill_again_no_screenshot", False)
    assert client.get("/api/browser/fills", headers=EXTENSION).json() == []
    for _ in range(2):  # the candidate asks again, twice: listed once, filled once
        assert client.post(f"/api/applications/{app_id}/fill-again").status_code == 204
    listed = client.get("/api/browser/fills", headers=EXTENSION).json()
    assert [fill["application_id"] for fill in listed] == [app_id]
    posted = client.post(f"/api/browser/fills/{app_id}", json=REFILLED, headers=EXTENSION)
    twice = client.post(f"/api/browser/fills/{app_id}", json=REFILLED, headers=EXTENSION)
    assert (posted.status_code, twice.status_code) == (204, 409)
    assert (data_dir / "applications" / str(app_id) / "filled.png").read_bytes() == NEW_PNG
    moved = [(c.from_state, c.to_state) for c in _changes(engine, app_id)]
    assert moved == [("validated", "reviewed")]


def test_a_tab_brought_forward_ends_the_ask_and_changes_nothing_else(
    data_dir: Path, engine: Engine, client: TestClient
):
    app_id = _app(engine, data_dir, "validated", review_problems=OLD)
    assert client.post(f"/api/applications/{app_id}/fill-again").status_code == 204

    brought = client.post(f"/api/browser/fills/{app_id}/brought-forward", headers=EXTENSION)
    twice = client.post(f"/api/browser/fills/{app_id}/brought-forward", headers=EXTENSION)

    assert (brought.status_code, twice.status_code) == (204, 409)
    app = _get(engine, app_id)
    assert (app.state, app.fill_error, app.fill_again_at) == ("validated", None, None)
    assert (app.review_problems, app.review_error) == (OLD, None)  # nothing refilled: no review
    assert app.filled_fields == FIRST  # the candidate's edits in the tab are not overwritten
    assert (data_dir / "applications" / str(app_id) / "filled.png").read_bytes() == OLD_PNG
    assert _changes(engine, app_id) == []
    assert client.get("/api/browser/fills", headers=EXTENSION).json() == []
    assert client.get("/api/browser/sends", headers=EXTENSION).json() == []
    review = client.get(f"/api/applications/{app_id}/review").json()
    assert (review["fill_again"], review["fill_error"]) == (False, None)


def test_a_refill_is_reviewed_again_and_shows_only_the_new_problems(data_dir: Path, engine: Engine):
    app_id = _app(engine, data_dir, "form_checked", review_problems=OLD)
    backend = _ScriptedBackend([_found(NEW)])

    with _watching(data_dir, backend) as client:
        assert client.post(f"/api/applications/{app_id}/fill-again").status_code == 204
        posted = client.post(f"/api/browser/fills/{app_id}", json=REFILLED, headers=EXTENSION)
        review = client.get(f"/api/applications/{app_id}/review").json()

    assert posted.status_code == 204
    assert [spec.name for spec in backend.specs] == ["review"]
    assert '"value": "Jeanne D."' in backend.specs[0].input  # the new fields are reviewed
    assert (review["state"], review["problems"], review["review_error"]) == (
        "reviewed", [NEW], None,
    )  # fmt: skip
    moved = [(c.from_state, c.to_state, c.actor) for c in _changes(engine, app_id)]
    assert moved == [("form_checked", "reviewed", "filling")]


def test_a_review_failed_after_a_refill_is_shown_stays_reviewed_and_a_second_ask_is_safe(
    data_dir: Path, engine: Engine
):
    app_id = _app(engine, data_dir, "validated", review_problems=OLD)
    backend = _ScriptedBackend([AgentError("review", FailureKind.TIMEOUT), _found(NEW)])

    with _watching(data_dir, backend) as client:
        assert client.post(f"/api/applications/{app_id}/authorize-send").status_code == 204
        assert client.post(f"/api/applications/{app_id}/fill-again").status_code == 204
        failed = client.post(f"/api/browser/fills/{app_id}", json=REFILLED, headers=EXTENSION)
        shown = client.get(f"/api/applications/{app_id}/review").json()
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()
        asked = client.post(f"/api/applications/{app_id}/fill-again")
        listed = client.get("/api/browser/fills", headers=EXTENSION).json()
        again = client.post(f"/api/browser/fills/{app_id}", json=REFILLED, headers=EXTENSION)
        review = client.get(f"/api/applications/{app_id}/review").json()

    assert failed.status_code == 204
    assert (shown["state"], shown["problems"], shown["send_authorized"]) == (
        "reviewed", None, False,
    )  # fmt: skip
    assert shown["review_error"] is not None and "timeout" in shown["review_error"]
    assert sends == []
    assert asked.status_code == 204
    assert listed == [{"application_id": app_id, **SERVED}]
    assert again.status_code == 204
    assert (review["state"], review["problems"], review["review_error"]) == (
        "reviewed", [NEW], None,
    )  # fmt: skip
    assert len(backend.specs) == 2
    moved = [(c.from_state, c.to_state, c.actor) for c in _changes(engine, app_id)]
    assert moved == [("validated", "reviewed", "filling")]  # the second refill moves nothing
    assert _get(engine, app_id).send_authorized_at is None


def test_a_tab_cannot_be_brought_forward_without_an_ask_or_for_another_candidate_or_origin(
    data_dir: Path, engine: Engine, client: TestClient
):
    unasked = _app(engine, data_dir, "validated")
    foreign = _app(engine, data_dir, "validated", user_id=2)

    answers = [client.post(f"/api/browser/fills/{i}/brought-forward", headers=EXTENSION)
               for i in (unasked, foreign, 999)]  # fmt: skip
    web = client.post(f"/api/browser/fills/{unasked}/brought-forward",
                      headers={"Origin": "https://evil.example"})  # fmt: skip

    assert [a.status_code for a in answers] == [409, 404, 404]
    assert web.status_code == 403


def test_a_refilled_form_cannot_be_checked_before_its_review_arrives(
    data_dir: Path, engine: Engine
):
    app_id = _app(engine, data_dir, "reviewed", review_problems=None)

    with _watching(data_dir, _ScriptedBackend([])) as client:
        refused = client.post(f"/api/applications/{app_id}/form-checked")
        review = client.get(f"/api/applications/{app_id}/review").json()

    assert refused.status_code == 409
    assert review["state"] == "reviewed"  # nothing moved, no label recorded
    assert _changes(engine, app_id) == []
