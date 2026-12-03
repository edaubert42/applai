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
from applai.models import AgentRun, Application, DraftAnswer, Label, Offer, StateChange
from applai.orchestrator import ApplicationState
from applai.scan import Watch

EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
FORM = "https://jobs.lever.co/pivoine/1/apply"
SENTENCE = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
FAILED = AgentError("drafting", FailureKind.UNKNOWN)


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
    assert _get(engine, application_id).draft_error == "agent drafting failed: unknown"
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
    assert _runs(engine) == [("drafting", "unknown"), ("drafting", "ok"), ("drafting_judge", "ok")]


def test_a_drafting_that_fails_again_after_its_retry_is_not_retried_but_marked_blocked(
    data_dir: Path, engine: Engine
):
    watch = _watch(FakeBackend([FAILED, FAILED]))
    application_id = _failed_drafting(engine, data_dir, watch)

    for minutes in (3, 6, 9):
        _tick(engine, data_dir, watch, minutes)

    assert _runs(engine) == [("drafting", "unknown")] * 2
    with _client(data_dir, watch) as client:
        row = _row(client, application_id)
    assert row["state"] == "form_captured"
    assert row["blocked"] == {
        "stage": "drafting", "error": "agent drafting failed: unknown", "step": "retry"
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
    assert drafting == [("drafting", "unknown"), *([("drafting", "ok")] if retried else [])]
    assert _get(engine, application_id).state == state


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
            ("retried", "drafting", "agent drafting failed: unknown", None),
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


def test_a_tick_that_fails_is_logged_and_the_next_tick_runs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setattr(supervisor, "EVERY_S", 0.01)
    calls: list[int] = []

    def tick() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database is locked")

    schedule = supervisor.Schedule(tick)
    schedule.start()
    deadline = time.monotonic() + 10
    while len(calls) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    schedule.stop()
    assert len(calls) >= 2
    assert any("supervisor tick failed" in r.message and r.exc_info for r in caplog.records)


# The supervisor's fixes (#471): an agent picks one action code lists, code carries it out.
CLOSED_PAGE = "La page de l'offre indique qu'elle ne prend plus de candidatures."
HANDED = "Je ne peux pas vérifier la page de l'offre : à confirmer par la candidate."
BELOW_VALIDATED = ["created", "form_captured", "drafted", "answers_checked", "filled", "reviewed",
                   "form_checked"]  # fmt: skip
CLOSED_MARK = {"stage": "watch", "error": "offer_closed", "step": "check_offer"}


def _choice(action: str, reason: str = CLOSED_PAGE) -> AgentResult:
    return _result("claude-sonnet-5-5", {"action": action, "reason": reason})


def _closed(engine: Engine, state: str, fields: list[dict[str, Any]] | None = None) -> int:
    """An application whose offer the site closed (applai.closed): its id."""
    fields = [*IDENTITY, QUESTION] if fields is None else fields
    application_id = _application(engine, state, fields)
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, application_id).offer_id
        session.get_one(Offer, offer_id).closed_at = datetime(2026, 12, 2, 8)
    return application_id


def _told(client: TestClient, application_id: int) -> list[tuple[str, str | None]]:
    """Each supervision of the Trace: its action and its reason."""
    trace = client.get(f"/api/applications/{application_id}/trace").json()
    return [(s["action"], s["reason"]) for s in trace["supervisions"]]


def _moves(engine: Engine, application_id: int) -> list[tuple[str | None, str, str]]:
    with Session(engine) as session:
        changes = session.scalars(
            select(StateChange).where(StateChange.application_id == application_id)
        )
        return [(c.from_state, c.to_state, c.actor) for c in changes]


def _labels(engine: Engine, application_id: int) -> list[tuple[str, str, list[str], bool]]:
    with Session(engine) as session:
        labels = session.scalars(select(Label).where(Label.application_id == application_id))
        return [(x.level, x.decision, x.reasons, x.correction) for x in labels]


@pytest.mark.parametrize("state", BELOW_VALIDATED)
def test_an_application_whose_offer_closed_is_dropped_by_the_supervisor_with_offer_closed(
    data_dir: Path, engine: Engine, state: str
):
    application_id = _closed(engine, state)
    backend = FakeBackend([_choice("drop_closed")])

    _tick(engine, data_dir, _watch(backend), minutes=0)

    assert [(s.name, s.model, s.effort) for s in backend.specs] == [
        ("supervisor", "claude-sonnet-5-5", "medium")
    ]
    assert _get(engine, application_id).state == "dropped"
    assert _moves(engine, application_id) == [(state, "dropped", "supervisor")]
    # The label drop_application writes for a closed offer: no correction for Insights.
    assert _labels(engine, application_id) == [("application", "dropped", ["offer_closed"], False)]
    assert _runs(engine) == [("supervisor", "ok")]


REFUSED = _choice("clear_answer", "La réponse contredit l'offre.")


def test_after_two_fixes_that_leave_it_blocked_the_supervisor_hands_over_without_a_third(
    data_dir: Path, engine: Engine
):
    application_id = _closed(engine, "drafted")
    backend = FakeBackend([REFUSED, REFUSED, _choice("drop_closed")])
    watch = _watch(backend)

    for minutes in (3, 8, 13, 18):
        _tick(engine, data_dir, watch, minutes)

    assert len(backend.specs) == 2  # no third model call, no third fix
    with _client(data_dir, watch) as client:
        assert [action for action, _ in _told(client, application_id)] == [
            "refused", "refused", "handed_over"
        ]  # fmt: skip
        row = _row(client, application_id)
    assert (row["state"], row["blocked"]) == ("drafted", CLOSED_MARK)
    assert _moves(engine, application_id) == []


@pytest.mark.parametrize("action", ["send", "authorize_send", "clear_answer", "cut_sentence"])
def test_an_action_outside_the_list_is_refused_in_the_trace_and_changes_nothing(
    data_dir: Path, engine: Engine, action: str
):
    application_id = _closed(engine, "form_checked")
    watch = _watch(FakeBackend([_choice(action)]))

    with _client(data_dir, watch) as client:
        _tick(engine, data_dir, watch)
        told = _told(client, application_id)
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()
        row = _row(client, application_id)

    assert len(told) == 1
    assert told[0][0] == "refused"
    assert action in (told[0][1] or "")
    assert (row["state"], row["blocked"]) == ("form_checked", None)  # asked again next tick
    assert _moves(engine, application_id) == []
    assert _labels(engine, application_id) == []
    assert _get(engine, application_id).send_authorized_at is None
    assert sends == []


def test_a_failed_model_call_is_in_agent_runs_changes_nothing_and_no_fix_runs_twice(
    data_dir: Path, engine: Engine
):
    application_id = _closed(engine, "reviewed")
    timeout = AgentError("supervisor", FailureKind.TIMEOUT)
    backend = FakeBackend([timeout, _choice("drop_closed"), _choice("drop_closed")])
    watch = _watch(backend)

    _tick(engine, data_dir, watch)
    assert _runs(engine) == [("supervisor", "timeout")]
    assert _get(engine, application_id).state == "reviewed"
    assert _labels(engine, application_id) == []

    for minutes in (8, 13):
        _tick(engine, data_dir, watch, minutes)

    assert _runs(engine) == [("supervisor", "timeout"), ("supervisor", "ok")]
    assert _moves(engine, application_id) == [("reviewed", "dropped", "supervisor")]
    assert len(_labels(engine, application_id)) == 1
    with _client(data_dir, watch) as client:
        assert [action for action, _ in _told(client, application_id)] == ["failed", "fixed"]


def test_failed_model_calls_never_count_toward_the_two_tries_so_an_outage_hands_nothing_over(
    data_dir: Path, engine: Engine
):
    application_id = _closed(engine, "reviewed")
    down = AgentError("supervisor", FailureKind.TIMEOUT)
    backend = FakeBackend([down, down, down, _choice("drop_closed")])
    watch = _watch(backend)

    for minutes in (3, 8, 13, 18):
        _tick(engine, data_dir, watch, minutes)

    with _client(data_dir, watch) as client:
        assert [action for action, _ in _told(client, application_id)] == [
            "failed", "failed", "failed", "fixed"
        ]  # fmt: skip
    assert _moves(engine, application_id) == [("reviewed", "dropped", "supervisor")]


def test_after_a_fix_no_answer_gains_a_word_and_nothing_is_authorized_or_queued_to_send(
    data_dir: Path, engine: Engine
):
    application_id = _closed(engine, "drafted")
    sentences = [{"text": SENTENCE, "facts": ["F3"]}]
    with Session(engine) as session, session.begin():
        session.add(DraftAnswer(user_id=1, application_id=application_id, kind="question",
                                field_index=3, label=QUESTION["label"], sentences=sentences,
                                text=SENTENCE))  # fmt: skip
    watch = _watch(FakeBackend([_choice("drop_closed")]))

    with _client(data_dir, watch) as client:
        _tick(engine, data_dir, watch)
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    with Session(engine) as session:
        answers = session.scalars(select(DraftAnswer)).all()
        texts = " ".join(f"{a.text} {a.edited_text or ''}" for a in answers)
        assert set(texts.split()) <= set(SENTENCE.split())
        assert [(a.sentences, a.status) for a in answers] == [(sentences, "pending")]
    application = _get(engine, application_id)
    assert (application.state, application.send_authorized_at) == ("dropped", None)
    assert sends == []


def test_each_fix_and_hand_over_shows_in_the_trace_with_the_agents_reason(
    data_dir: Path, engine: Engine
):
    dropped = _closed(engine, "filled")
    handed = _closed(engine, "created", fields=[])
    watch = _watch(FakeBackend([_choice("drop_closed"), _choice("hand_over", HANDED)]))

    _tick(engine, data_dir, watch)
    _tick(engine, data_dir, watch, minutes=8)  # handed over: not asked again

    with _client(data_dir, watch) as client:
        assert _told(client, dropped) == [("fixed", CLOSED_PAGE)]
        assert _told(client, handed) == [("handed_over", HANDED)]
        assert _acts(client, handed) == [("handed_over", "watch", "offer_closed", "check_offer")]
        row = _row(client, handed)
    assert (row["state"], row["blocked"]) == ("created", CLOSED_MARK)
