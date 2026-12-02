"""The supervisor: a blocked application is retried once when that is safe, else marked
blocked with the step the candidate takes; it never touches an application that moves."""

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from demo_profile import profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai import supervisor
from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.drafting import draft_in_background
from applai.models import AgentRun, Application, Offer
from applai.orchestrator import ApplicationState
from applai.scan import Watch

EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
FORM = "https://jobs.lever.co/pivoine/1/apply"
SENTENCE = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
FAILED = AgentError("drafting", FailureKind.EXIT)


def _field(label: str, kind: str, options: list[str] | None = None) -> dict[str, Any]:
    return {"label": label, "type": kind, "required": True, "options": options or []}


IDENTITY = [_field("Prénom", "text"), _field("Nom", "text"), _field("CV", "file")]
QUESTION = _field("Pourquoi Pivoine Analytics ?", "textarea")  # field 3
CONTRACT = _field("Contrat souhaité", "select", ["CDI", "CDD", "Stage"])  # field 3
PLAN = [{"field": 0, "label": "Prénom", "kind": "fill", "value": "Jeanne"}]


def _result(model: str, output: dict[str, Any]) -> AgentResult:
    usage = Usage(model=model, duration_ms=900, input_tokens=400, output_tokens=60)
    return AgentResult(output=output, usage=usage)


ANSWER = _result("claude-opus-5-5", {"answers": {"3": [{"text": SENTENCE, "facts": ["F3"]}]}})
SUPPORTED = _result("claude-sonnet-5-5", {"verdicts": [{"supported": True, "reason": None}]})
CHOICE = _result("claude-sonnet-5-5", {"choices": {"3": ["CDI"]}})


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    profile = profile_without_cv_sources()
    (tmp_path / "profile.yaml").write_text(f"{profile}\ncv: cv/jeanne-dupont.pdf\n")
    (tmp_path / "cv").mkdir()
    (tmp_path / "cv" / "jeanne-dupont.pdf").write_bytes(b"%PDF-1.4 fictional CV")
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    engine = open_database(data_dir)
    yield engine
    engine.dispose()


def _watch(backend: FakeBackend) -> Watch:
    return Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)


def _client(data_dir: Path, watch: Watch) -> TestClient:
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    return TestClient(app, base_url="http://127.0.0.1")


def _in(minutes: int) -> Callable[[], datetime]:
    """A clock that many minutes from now."""
    return lambda: datetime.now(UTC) + timedelta(minutes=minutes)


def _tick(engine: Engine, data_dir: Path, watch: Watch, minutes: int = 3) -> None:
    supervisor.tick(engine, data_dir, watch.runner, _in(minutes))


def _application(engine: Engine, state: str, fields: list[dict[str, Any]], **more: Any) -> int:
    """An application of the fictional Pivoine Analytics, put in state directly: its id."""
    more = {"form_url": FORM, **more}
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer", company="Pivoine Analytics",
                      description="Pivoine Analytics suit les prêts des bibliothèques.",
                      state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state,
                                  form_fields=fields, **more)  # fmt: skip
        session.add(application)
        session.flush()
        return application.id


def _get(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def _row(client: TestClient, application_id: int) -> dict[str, Any]:
    groups = client.get("/api/applications").json()
    return next(row for rows in groups.values() for row in rows if row["id"] == application_id)


def _acts(client: TestClient, application_id: int) -> list[tuple[str, str, str, str | None]]:
    trace = client.get(f"/api/applications/{application_id}/trace").json()
    return [(s["action"], s["stage"], s["error"], s["step"]) for s in trace["supervisions"]]


def _runs(engine: Engine) -> list[tuple[str, str]]:
    with Session(engine) as session:
        return [
            (r.agent, r.outcome) for r in session.scalars(select(AgentRun).order_by(AgentRun.id))
        ]


def _failed_drafting(engine: Engine, data_dir: Path, watch: Watch) -> int:
    """An application whose Drafting just failed with an agent error, as in the background."""
    application_id = _application(engine, "form_captured", [*IDENTITY, QUESTION])
    draft_in_background(engine, data_dir, watch.runner, application_id)
    assert _get(engine, application_id).draft_error == "agent drafting failed: exit"
    return application_id


def test_a_drafting_failed_with_an_agent_error_is_drafted_again_once_without_the_candidate(
    data_dir: Path, engine: Engine
):
    watch = _watch(FakeBackend([FAILED, ANSWER, SUPPORTED]))
    application_id = _failed_drafting(engine, data_dir, watch)

    _tick(engine, data_dir, watch, minutes=1)  # under 2 minutes old: left alone
    assert _get(engine, application_id).state == "form_captured"
    _tick(engine, data_dir, watch)

    application = _get(engine, application_id)
    assert (application.state, application.draft_error) == ("drafted", None)
    assert _runs(engine) == [("drafting", "exit"), ("drafting", "ok"), ("drafting_judge", "ok")]


def test_a_drafting_that_fails_again_after_its_retry_is_not_retried_but_marked_blocked(
    data_dir: Path, engine: Engine
):
    watch = _watch(FakeBackend([FAILED, FAILED]))
    application_id = _failed_drafting(engine, data_dir, watch)

    for minutes in (3, 6, 9):
        _tick(engine, data_dir, watch, minutes)

    assert _runs(engine) == [("drafting", "exit")] * 2
    with _client(data_dir, watch) as client:
        row = _row(client, application_id)
    assert row["state"] == "form_captured"
    assert row["blocked"] == {
        "stage": "drafting", "error": "agent drafting failed: exit", "step": "retry"
    }  # fmt: skip


def test_a_fill_failed_without_a_screenshot_is_planned_again_once_then_marked_blocked(
    data_dir: Path, engine: Engine
):
    application_id = _application(engine, "answers_checked", [*IDENTITY, CONTRACT],
                                  fill_plan=PLAN, fill_error="fill_no_screenshot",
                                  fill_failed_at=datetime(2026, 12, 2, 9))  # fmt: skip
    backend = FakeBackend([CHOICE])
    watch = _watch(backend)
    with _client(data_dir, watch) as client:
        _tick(engine, data_dir, watch)
        fills = client.get("/api/browser/fills", headers=EXTENSION).json()
        assert [fill["application_id"] for fill in fills] == [application_id]
        assert _row(client, application_id)["blocked"] is None
        failure = {"reason": "no_screenshot"}
        url = f"/api/browser/fills/{application_id}/failure"
        assert client.post(url, json=failure, headers=EXTENSION).status_code == 204
        _tick(engine, data_dir, watch, minutes=6)
        _tick(engine, data_dir, watch, minutes=9)
        row = _row(client, application_id)
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    assert [spec.name for spec in backend.specs] == ["filling"]  # planned again once
    assert row["state"] == "answers_checked"
    assert row["blocked"] == {"stage": "filling", "error": "fill_no_screenshot", "step": "retry"}
    assert _get(engine, application_id).send_authorized_at is None
    assert sends == []


NEEDS_CANDIDATE = {
    "form_sign_in_needed": ("created", {"form_url_error": "form_sign_in_needed"},
                            "form_capture", "sign_in"),
    "form_not_allowed": ("created", {"form_url_error": "form_not_allowed"},
                         "form_capture", "check_extension"),
    "linkedin_no_link": ("created", {"form_url": None, "form_url_error": "linkedin_no_link"},
                         "form_capture", "paste_form_url"),
    "jobteaser_no_link": ("created", {"form_url": None, "form_url_error": "jobteaser_no_link"},
                          "form_capture", "paste_form_url"),
    "page_no_form": ("created", {"form_url": None, "form_url_error": "page_no_form"},
                     "form_capture", "paste_form_url"),
    "send_captcha": ("validated", {"send_error": "send_captcha"}, "send", "send_by_hand"),
    "drafting_refused": ("form_captured", {"draft_error": "Drafting refused: a forbidden fact."},
                         "drafting", "retry"),
    "fill_not_allowed": ("answers_checked", {"fill_plan": PLAN, "fill_error": "fill_not_allowed"},
                         "filling", "check_extension"),
}  # fmt: skip


@pytest.mark.parametrize("case", NEEDS_CANDIDATE)
def test_a_failure_that_needs_the_candidate_is_never_retried_and_marked_blocked_at_once(
    data_dir: Path, engine: Engine, case: str
):
    state, errors, stage, step = NEEDS_CANDIDATE[case]
    application_id = _application(engine, state, [*IDENTITY, CONTRACT], **errors)
    backend = FakeBackend([])
    watch = _watch(backend)

    _tick(engine, data_dir, watch, minutes=0)  # the first tick, however young the failure
    _tick(engine, data_dir, watch, minutes=60)

    error = next(value for key, value in errors.items() if key.endswith("_error"))
    with _client(data_dir, watch) as client:
        row = _row(client, application_id)
        assert _acts(client, application_id) == [("blocked", stage, error, step)]  # marked once
    assert backend.specs == []
    assert (row["state"], row["blocked"]) == (state, {"stage": stage, "error": error, "step": step})


@pytest.mark.parametrize("state", list(ApplicationState))
def test_an_application_with_no_error_is_never_touched(data_dir: Path, engine: Engine, state: str):
    application_id = _application(engine, state, [*IDENTITY, QUESTION], fill_plan=PLAN)
    backend = FakeBackend([])
    watch = _watch(backend)

    _tick(engine, data_dir, watch, minutes=24 * 60)

    with _client(data_dir, watch) as client:
        row = _row(client, application_id)
        assert _acts(client, application_id) == []
    assert backend.specs == []
    assert (row["state"], row["blocked"]) == (state, None)


def _retried_by_the_candidate(client: TestClient, application_id: int) -> None:
    assert client.post(f"/api/applications/{application_id}/draft").status_code == 202


def _dropped_by_the_candidate(client: TestClient, application_id: int) -> None:
    body = {"reasons": ["salary"]}
    assert client.post(f"/api/applications/{application_id}/drop", json=body).status_code == 204


@pytest.mark.parametrize("act", [_retried_by_the_candidate, _dropped_by_the_candidate])
def test_nothing_runs_twice_when_the_candidate_acts_before_the_tick(
    data_dir: Path, engine: Engine, act: Callable[[TestClient, int], None]
):
    watch = _watch(FakeBackend([FAILED, ANSWER, SUPPORTED, ANSWER, SUPPORTED]))
    application_id = _failed_drafting(engine, data_dir, watch)
    with _client(data_dir, watch) as client:
        act(client, application_id)
        state = _get(engine, application_id).state
        _tick(engine, data_dir, watch)
        assert _acts(client, application_id) == []

    drafting = [run for run in _runs(engine) if run[0] == "drafting"]
    retried = act is _retried_by_the_candidate
    assert drafting == [("drafting", "exit"), *([("drafting", "ok")] if retried else [])]
    assert _get(engine, application_id).state == state


def test_a_tick_during_the_candidates_retry_runs_nothing(data_dir: Path, engine: Engine):
    hold = threading.Event()
    watch = _watch(FakeBackend([FAILED, ANSWER, SUPPORTED], hold))
    hold.set()
    application_id = _failed_drafting(engine, data_dir, watch)
    hold.clear()
    with _client(data_dir, watch) as client, ThreadPoolExecutor() as pool:
        backend = watch.runner.backend
        assert isinstance(backend, FakeBackend)
        backend.started.clear()
        posted = pool.submit(_retried_by_the_candidate, client, application_id)
        try:
            assert backend.started.wait(10)
            _tick(engine, data_dir, watch)
        finally:
            hold.set()
            posted.result(10)

    assert [run[0] for run in _runs(engine)] == ["drafting", "drafting", "drafting_judge"]
    assert _get(engine, application_id).state == "drafted"


def test_an_application_dropped_while_the_tick_retries_another_is_not_retried(
    data_dir: Path, engine: Engine
):
    hold = threading.Event()
    hold.set()
    backend = FakeBackend([FAILED, FAILED, ANSWER, SUPPORTED], hold)
    watch = _watch(backend)
    first = _failed_drafting(engine, data_dir, watch)
    second = _failed_drafting(engine, data_dir, watch)
    hold.clear()
    backend.started.clear()
    with _client(data_dir, watch) as client, ThreadPoolExecutor() as pool:
        ticked = pool.submit(_tick, engine, data_dir, watch)
        try:
            assert backend.started.wait(10)  # the retry of the first runs: the tick read both
            _dropped_by_the_candidate(client, second)
        finally:
            hold.set()
            ticked.result(10)
        assert _acts(client, second) == []

    assert _get(engine, first).state == "drafted"
    assert _get(engine, second).state == "dropped"
    assert [run[0] for run in _runs(engine)].count("drafting") == 3


def test_each_retry_and_each_blocked_mark_shows_in_the_trace_with_its_reason(
    data_dir: Path, engine: Engine
):
    watch = _watch(FakeBackend([FAILED, AgentError("drafting", FailureKind.TIMEOUT)]))
    application_id = _failed_drafting(engine, data_dir, watch)
    _tick(engine, data_dir, watch)
    _tick(engine, data_dir, watch, minutes=6)

    with _client(data_dir, watch) as client:
        assert _acts(client, application_id) == [
            ("retried", "drafting", "agent drafting failed: exit", None),
            ("blocked", "drafting", "agent drafting failed: timeout", "retry"),
        ]


def test_the_app_with_a_watch_checks_on_its_own_schedule(
    data_dir: Path, engine: Engine, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(supervisor, "EVERY_S", 0.05)
    application_id = _application(engine, "created", [], form_url_error="form_sign_in_needed")
    with _client(data_dir, _watch(FakeBackend([]))) as client:
        deadline = time.monotonic() + 10
        while _row(client, application_id)["blocked"] is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _row(client, application_id)["blocked"] is not None
