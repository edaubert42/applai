"""Code fill, round one (ADR 0019): the form the extension reads in a copilot tab is captured, and
the fields code knows without a model are planned. In the real app on a real database; the
models are mocked."""

import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session
from test_form_reader import EXTENSION, Chrome, _app, _read  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

from applai.agents import Backend, FakeBackend
from applai.models import Application, StateChange
from applai.texts.capture import MAX_FIELDS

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


def _field(label: str, kind: str) -> dict[str, Any]:
    return {"label": label, "type": kind, "required": True, "options": [], "section": None}


FORM = [
    _field("Prénom", "text"),
    _field("Nom", "text"),
    _field("E-mail", "email"),
    _field("Téléphone", "phone"),
    _field("CV", "file"),
    _field("Pourquoi Northwind ?", "textarea"),
]
IDENTITY = [
    (0, "Prénom", "Jeanne"),
    (1, "Nom", "Dupont"),
    (2, "E-mail", "jeanne.dupont@example.org"),
    (3, "Téléphone", "+33 6 00 00 00 00"),
]
NO_FORM = [_field("Recevoir les offres par e-mail", "email")]  # an offer's page: no file field


@pytest.fixture
def engine(scanned_engine: Engine, tmp_path: Path) -> Engine:
    write_profile_without_cv_sources(tmp_path)
    return scanned_engine


def _client(tmp_path: Path, backend: Backend) -> TestClient:
    return TestClient(_app(tmp_path, backend, clock=lambda: NOON), base_url="http://127.0.0.1")


def _start(client: TestClient, code_fill: bool | None = True) -> int:
    body = {"url": URL, "html": PAGE, "tab_id": TAB, "language": "fr", "photo": "auto"}
    extra = {} if code_fill is None else {"code_fill": code_fill}
    started = client.post("/api/browser/copilot", json=body | extra, headers=EXTENSION)
    assert started.status_code == 202, started.text
    return started.json()["application_id"]


def _post(
    client: TestClient, aid: int, fields: list[dict[str, Any]] = FORM, tab: int = TAB, **read: Any
) -> Any:
    body = {"tab_id": tab, "url": URL, "fields": fields, "send": True, "google_sign_in": False}
    return client.post(f"/api/browser/code-fills/{aid}", json=body | read, headers=EXTENSION)


def _report(client: TestClient, aid: int, outcomes: dict[int, str], tab: int = TAB) -> Any:
    actions = [{"field": field, "outcome": outcome} for field, outcome in outcomes.items()]
    return client.post(
        f"/api/browser/code-fills/{aid}/filled",
        json={"tab_id": tab, "actions": actions},
        headers=EXTENSION,
    )


def _fills(answer: Any) -> list[tuple[int, str, str | list[str]]]:
    assert answer.status_code == 200, answer.text
    return [(a["field"], a["label"], a["value"]) for a in answer.json()["actions"]]


def _get(engine: Engine, aid: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, aid)


def _moves(engine: Engine, aid: int) -> list[tuple[str | None, str, str]]:
    with Session(engine) as session:
        rows = session.execute(
            select(StateChange.from_state, StateChange.to_state, StateChange.actor)
            .where(StateChange.application_id == aid)
            .order_by(StateChange.id)
        )
        return [(row.from_state, row.to_state, row.actor) for row in rows]


def _agents(backend: FakeBackend) -> list[str]:
    return [spec.name for spec in backend.specs]


CAPTURED = ("created", "form_captured", "form_capture")


def test_a_read_with_a_cv_field_is_captured_drafted_once_locked_and_answered_its_identity(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()  # Drafting finds no result: it fails, after its one start

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        answer = _post(client, aid)
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()

    application = _get(engine, aid)
    assert answer.json()["answer"] == "fill"
    assert _fills(answer) == IDENTITY  # no attach: the CV is round two's
    assert {a["kind"] for a in answer.json()["actions"]} == {"fill"}
    assert application.form_fields == [{k: v for k, v in f.items() if v is not None} for f in FORM]
    assert CAPTURED in _moves(engine, aid)
    assert application.read_in_chrome_at is None  # read by code, not by the form_reader
    assert _agents(backend) == ["drafting"]  # started once, and no form_reader
    assert application.lock_tab == TAB
    assert [(lock["application_id"], lock["tab_id"]) for lock in locks] == [(aid, TAB)]


def test_a_read_with_no_form_is_answered_agent_and_the_form_reader_reads_that_tab(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(_read(error="chrome_not_connected"))

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        answer = _post(client, aid, NO_FORM, google_sign_in=True)

    application = _get(engine, aid)
    assert (answer.status_code, answer.json()) == (200, {"answer": "agent", "actions": []})
    assert _agents(backend) == ["form_reader"]
    assert json.loads(backend.specs[0].input)["tab_id"] == TAB
    assert (application.state, application.form_fields) == ("created", None)
    assert application.google_sign_in is True  # kept for the sign-in's issue


@pytest.mark.parametrize(
    ("code_fill", "agents"), [(True, []), (False, ["form_reader"]), (None, ["form_reader"])]
)
def test_a_start_with_code_fill_starts_no_form_reader_and_one_without_it_does(
    tmp_path: Path, engine: Engine, code_fill: bool | None, agents: list[str]
):
    backend = Chrome(_read(error="chrome_not_connected"))

    with _client(tmp_path, backend) as client:
        aid = _start(client, code_fill)

    assert _agents(backend) == agents
    assert _get(engine, aid).state == "created"


def test_a_report_keeps_the_actions_that_hold_from_the_next_answers_which_wait_for_drafting(
    tmp_path: Path, engine: Engine
):
    hold = threading.Event()
    backend = FakeBackend([], hold=hold)  # Drafting runs until hold is set

    with _client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = _start(client)
        captured = pool.submit(_post, client, aid)
        try:
            assert backend.started.wait(10)
            first = _report(client, aid, {0: "held", 1: "held"})
            rest = _post(client, aid)
            second = _report(client, aid, {2: "held", 3: "not_held"})
            waiting = _post(client, aid)
        finally:
            hold.set()
        assert _fills(captured.result(30)) == IDENTITY

    assert (first.status_code, second.status_code) == (204, 204)
    assert (rest.json()["answer"], _fills(rest)) == ("fill", IDENTITY[2:])
    assert (waiting.status_code, waiting.json()) == (200, {"answer": "wait", "actions": []})
    assert _get(engine, aid).code_reports == {
        "0": "held",
        "1": "held",
        "2": "held",
        "3": "not_held",
    }
    assert _agents(backend) == ["drafting"]


def test_a_profile_applai_cannot_read_answers_500_stores_nothing_and_the_next_read_captures_once(
    tmp_path: Path, engine: Engine
):
    profile = (tmp_path / "profile.yaml").read_text(encoding="utf-8")
    backend = Chrome()

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        (tmp_path / "profile.yaml").write_text("identity: [", encoding="utf-8")
        broken = _post(client, aid)
        application = _get(engine, aid)
        assert (broken.status_code, application.state, application.form_fields) == (
            500,
            "created",
            None,
        )
        assert (application.lock_tab, application.google_sign_in, _agents(backend)) == (
            None,
            None,
            [],
        )
        (tmp_path / "profile.yaml").write_text(profile, encoding="utf-8")
        fixed = _post(client, aid)

    assert _fills(fixed) == IDENTITY
    assert _moves(engine, aid).count(CAPTURED) == 1
    assert _agents(backend) == ["drafting"]


TOO_MANY = [_field(f"Question {n}", "text") for n in range(MAX_FIELDS + 1)]


@pytest.mark.parametrize("refused", [TOO_MANY, [*FORM[:4], _field("Date de début", "date")]])
def test_a_read_applai_refuses_stores_nothing_and_the_right_read_after_captures_once(
    tmp_path: Path, engine: Engine, refused: list[dict[str, Any]]
):
    backend = Chrome()

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        answer = _post(client, aid, refused)
        application = _get(engine, aid)
        assert (answer.status_code, application.state, application.form_fields) == (
            422,
            "created",
            None,
        )
        assert (application.lock_tab, _agents(backend)) == (None, [])
        right = _post(client, aid)
        again = _post(client, aid)

    assert (_fills(right), _fills(again)) == (IDENTITY, IDENTITY)
    assert _moves(engine, aid).count(CAPTURED) == 1
    assert _agents(backend) == ["drafting"]


def test_an_application_taken_over_by_hand_is_refused_409_and_nothing_is_captured(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()
    with _client(tmp_path, backend) as client:
        aid = _start(client)
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).by_hand_at = NOON
        answer = _post(client, aid)
        report = _report(client, aid, {0: "held"})

    application = _get(engine, aid)
    assert (answer.status_code, report.status_code) == (409, 409)
    assert (application.state, application.form_fields, application.lock_tab) == (
        "created",
        None,
        None,
    )
    assert _agents(backend) == []


def test_a_post_or_a_report_from_another_tab_than_the_copilot_one_is_refused_409(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, Chrome()) as client:
        aid = _start(client)
        other = _post(client, aid, tab=OTHER_TAB)
        captured = _post(client, aid)
        report = _report(client, aid, {0: "held"}, tab=OTHER_TAB)
        unknown = _report(client, aid, {5: "held"})  # the plan has no action on that field
        after = _post(client, aid)

    assert (other.status_code, captured.status_code, report.status_code) == (409, 200, 409)
    assert unknown.status_code == 422
    assert _fills(after) == IDENTITY  # nothing was kept from either report
    assert _moves(engine, aid).count(CAPTURED) == 1
    assert _get(engine, aid).code_reports is None


def _overlapping(client: TestClient, *calls: Callable[[], Any]) -> list[Any]:
    """Run calls at once, each pausing at its first read of an application until the others
    have read theirs: a call that reads only after another's commit goes on after 1 s."""
    met, seen = threading.Barrier(len(calls), timeout=1), set[int]()

    def reading(_: Any, __: Any, statement: str, *___: Any) -> None:
        if statement.startswith("SELECT applications.") and threading.get_ident() not in seen:
            seen.add(threading.get_ident())
            with suppress(threading.BrokenBarrierError):  # it read after another's commit
                met.wait()

    engine = client.app.state.engine  # type: ignore[attr-defined]
    event.listen(engine, "before_cursor_execute", reading)
    try:
        with ThreadPoolExecutor(len(calls)) as pool:
            return [future.result(30) for future in [pool.submit(call) for call in calls]]
    finally:
        event.remove(engine, "before_cursor_execute", reading)


def test_two_overlapping_reads_store_the_form_once_and_start_drafting_once(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        answers = _overlapping(client, lambda: _post(client, aid), lambda: _post(client, aid))

    assert [_fills(answer) for answer in answers] == [IDENTITY, IDENTITY]
    assert _moves(engine, aid).count(CAPTURED) == 1
    assert _agents(backend) == ["drafting"]


def test_two_overlapping_reports_both_keep_what_they_report(tmp_path: Path, engine: Engine):
    with _client(tmp_path, Chrome()) as client:
        aid = _start(client)
        _post(client, aid)
        reports = _overlapping(
            client,
            lambda: _report(client, aid, {0: "held"}),
            lambda: _report(client, aid, {1: "held"}),
        )
        after = _post(client, aid)

    assert [report.status_code for report in reports] == [204, 204]
    assert _fills(after) == IDENTITY[2:]
