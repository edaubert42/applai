"""The candidate takes over, in its own tab, a form an agent filled (#1380, ADR 0023): from then on
it is a copilot application, sent by the candidate's click. Real SQLite, migrations and app.

Paths of copilot_taken_over_at covered: the same post again, overlapping posts, a send, a
validation at the same moment, Review ending after, its retry, the supervisor's tick before and
after, a reopen, a drop and rescue, a new click."""

import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from copilot_pages import copilot as click
from copilot_sending import FIELDS, FILLED, NOON, PAGE1, PAGE2, WHY, Env, copilot_post, sending_app
from copilot_sending import env as env  # fixture
from fast_apply_forms import CLEAN, application_of, moves
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, AgentSpec, FakeBackend
from applai.app import create_app
from applai.apply import by_hand, copilot, copilot_take_over
from applai.control import supervisor
from applai.database import hold_write_lock
from applai.form import validation
from applai.form.review.problems import CV_MISSING, REQUIRED_EMPTY
from applai.models import AgentRun, Application, DraftAnswer, Label, Offer, Supervision
from applai.orchestrator import move
from applai.pipeline.review import review_in_background

TAB, OTHER = 812, 813  # sending_app's lock, another tab
AT = NOON.replace(tzinfo=None)
FAILED = "agent review failed: timeout"
ENGLISH = "We are looking for a data engineer to join our team and build the platform with us."
FRENCH = "Nous cherchons une personne pour rejoindre notre équipe et construire la plateforme."
HERE = {"Origin": "http://127.0.0.1"}  # applAI's own page


def _problem(severity: str, message: str) -> dict[str, Any]:
    return {"severity": severity, "field": "Ville", "message": message}


WARNING = _problem("warning", "À relire.")
EMPTY, NO_CV = _problem("blocking", REQUIRED_EMPTY), _problem("blocking", CV_MISSING)


def _filled(engine: Engine, state: str = "reviewed", **columns: Any) -> tuple[int, str]:
    """An application an agent filled in TAB, its review in: its id and its offer's URL."""
    base: dict[str, Any] = {"filled_fields": FILLED, "fill_count": 1, "review_problems": []}
    return sending_app(engine, state, copilot=False, **(base | columns))


def _take(client: TestClient, app_id: int, tab: int = TAB) -> tuple[int, Any]:
    answer = client.post(f"/api/browser/copilot/{app_id}/take-over", json={"tab_id": tab})
    return answer.status_code, answer.json()["detail"] if answer.content else None


def _row(engine: Engine, app_id: int) -> dict[str, Any]:
    app = application_of(engine, app_id)
    return {c.key: getattr(app, c.key) for c in inspect(Application).column_attrs}


def _runs(engine: Engine) -> list[str]:
    with Session(engine) as session:
        return list(session.scalars(select(AgentRun.agent).order_by(AgentRun.id)))


def _describe(engine: Engine, url: str, **columns: Any) -> None:
    with Session(engine) as session, session.begin():
        offer = session.scalars(select(Offer).where(Offer.url == url)).one()
        for name, value in columns.items():
            setattr(offer, name, value)


@pytest.mark.parametrize("state", ["filled", "reviewed", "form_checked"])
@pytest.mark.parametrize(
    ("problems", "error", "review", "text", "language"),
    [
        ([], None, "done", ENGLISH, "en"),
        ([WARNING, EMPTY], None, "done", FRENCH, "fr"),
        ([NO_CV], None, "done", FRENCH, "fr"),
        (None, FAILED, "failed", ENGLISH, "en"),
    ],
)
def test_a_form_an_agent_filled_becomes_the_candidates_in_its_tab(
    env: Env, state: str, problems: Any, error: str | None, review: str, text: str, language: str
):
    _, engine, _, client, _ = env
    app_id, url = _filled(engine, state, review_problems=problems, review_error=error)
    _describe(engine, url, description=text)
    assert _take(client, app_id) == (204, None)
    lock = {"application_id": app_id, "tab_id": TAB, "set": True, "send": "candidate"}
    lock |= {"allowed_hosts": ["jobs.example.org"], "copilot": True}
    assert client.get("/api/browser/locks").json() == [lock]
    status = client.get("/api/browser/copilot", params={"url": url}).json()
    assert (status["state"], status["language"], status["photo"]) == ("filled", language, "auto")
    assert (status["review"], status["by_code"]) == (review, False)
    shown = [problem["message"] for problem in status["problems"]]
    assert shown == [p["message"] for p in reversed(problems or [])]  # the blocking one first
    row = _row(engine, app_id)
    assert (row["copilot_at"], row["copilot_tab_id"]) == (AT, TAB)
    assert (row["filled_fields"], row["review_error"]) == (FILLED, error)
    assert moves(engine, app_id) == [(state, "filled", "candidate")][state == "filled" :]


@pytest.mark.parametrize(
    ("stopped", "kept"), [(None, "taken_over"), ("review_problem", "review_problem")]
)
def test_fast_apply_ends_with_its_own_reason_unless_it_had_stopped(
    env: Env, stopped: str | None, kept: str
):
    _, engine, _, client, _ = env
    app_id, _ = _filled(engine, fast_apply_at=AT, fast_apply_stopped=stopped)
    assert _take(client, app_id) == (204, None)
    assert _row(engine, app_id)["fast_apply_stopped"] == kept


@pytest.mark.parametrize(("problem", "reasons"), [(EMPTY, ["review_blocking"]), (WARNING, [])])
def test_the_candidates_send_is_recorded_as_copilots_once(
    env: Env, problem: dict[str, Any], reasons: list[str]
):
    _, engine, _, client, written = env
    app_id, _ = _filled(engine, "form_checked", review_problems=[problem])
    with Session(engine) as session, session.begin():  # the answers gate labeled its two answers
        offer = application_of(engine, app_id).offer_id
        ids: dict[str, Any] = {"user_id": 1, "offer_id": offer, "application_id": app_id}
        ids |= {"level": "answers", "decision": "accepted", "correction": False, "reasons": []}
        accepted = select(DraftAnswer.id).where(DraftAnswer.status == "accepted")
        session.add_all(Label(**ids, answer_id=i) for i in session.scalars(accepted))
    assert _take(client, app_id) == (204, None)
    changed = [PAGE1[0], {"label": "Ville", "value": "Villeurbanne"}, PAGE1[2], *PAGE2]
    changed[3] = {**PAGE2[0], "value": "Autre."}
    sent = [copilot_post(client, app_id, "sent", {"fields": changed}) for _ in range(2)]
    assert (sent, written) == ([204, 204], [app_id])
    review = client.get(f"/api/applications/{app_id}/review").json()
    assert (review["state"], review["send_corrections"]) == (
        "sent",
        [
            {"label": "Ville", "filled": "Lyon", "sent": "Villeurbanne"},
            {"label": PAGE2[0]["label"], "filled": WHY, "sent": "Autre."},
        ],
    )
    answers = client.get("/api/control").json()["levels"][1]  # the gate's two, then the edit
    assert (answers["level"], answers["labels"], answers["corrections"]) == ("answers", 3, 1)
    steps = client.get(f"/api/applications/{app_id}/trace").json()["steps"]
    assert [(s["to_state"], s["reasons"]) for s in steps] == [("filled", []), ("sent", reasons)]
    assert _take(client, app_id) == (409, copilot_take_over.SENT)


TAKEN = {"copilot_at": AT, "copilot_tab_id": TAB, "copilot_language": "fr"}
CLOSED = {"lock_tab": None, "fill_error": "fill_lock_failed"}


@pytest.mark.parametrize(
    ("state", "columns", "tab", "why"),
    [
        ("reviewed", {}, OTHER, copilot_take_over.OTHER_TAB),
        ("reviewed", CLOSED, TAB, copilot_take_over.TAB_LOST),
        ("reviewed", {"lock_tab": None}, TAB, copilot_take_over.TAB_LOST),  # rescued from a drop
        ("created", {"lock_tab": None}, TAB, copilot_take_over.TAB_GONE),
        ("answers_checked", CLOSED, TAB, copilot_take_over.TAB_GONE),
        ("created", {}, OTHER, copilot_take_over.OTHER_TAB),
        ("drafted", {"lock_tab": None, "read_tab": TAB}, OTHER, copilot_take_over.TAB_GONE),
        ("validated", {}, TAB, copilot_take_over.VALIDATED),
        ("validated", {"fill_again_at": AT}, TAB, copilot_take_over.VALIDATED),
        ("validated", {"send_authorized_at": AT}, TAB, copilot_take_over.VALIDATED),
        ("sent", {}, TAB, copilot_take_over.SENT),
        ("refused", {}, TAB, copilot_take_over.REFUSED),
        ("dropped", {}, TAB, copilot_take_over.DROPPED),
        ("filled", TAKEN, OTHER, copilot_take_over.ELSEWHERE),
        ("filled", TAKEN | {"copilot_tab_id": None}, OTHER, copilot.TAB_CLOSED),
        ("created", TAKEN, OTHER, copilot_take_over.ELSEWHERE),
        ("created", {"by_hand_at": AT}, TAB, by_hand.BY_HAND),
    ],
)
def test_a_refusal_names_its_cause_and_writes_nothing(
    env: Env, state: str, columns: dict[str, Any], tab: int, why: str
):
    _, engine, _, client, _ = env
    app_id, _ = _filled(engine, state, **columns)
    before = _row(engine, app_id)
    assert [_take(client, app_id, tab) for _ in range(2)] == [(409, why)] * 2
    assert (_row(engine, app_id), moves(engine, app_id)) == (before, [])


@pytest.mark.parametrize("agent", ["form_filler", "form_reader", "drafting"])
def test_a_stage_that_still_holds_the_application_refuses_it_until_it_ends(
    env: Env, monkeypatch: pytest.MonkeyPatch, agent: str
):
    _, engine, watch, client, _ = env
    monkeypatch.setattr(copilot_take_over, "WITHIN_S", 0.2)
    app_id, _ = _filled(engine)
    before = _row(engine, app_id)
    with watch.runner.lock(agent, application_id=app_id):
        assert _take(client, app_id) == (409, copilot_take_over.STILL_WORKING)
    assert _row(engine, app_id) == before
    assert _take(client, app_id) == (204, None)
    watch.runner.lock(agent, application_id=app_id).release()  # free again


def test_unknown_foreign_invalid_other_origin_and_demo_posts_are_refused(env: Env):
    tmp_path, engine, _, client, _ = env
    (app_id, _), (foreign, _) = _filled(engine), _filled(engine, user_id=2)
    before = _row(engine, app_id)
    assert [_take(client, i)[0] for i in (999, foreign)] == [404, 404]
    assert _take(client, app_id, -1)[0] == 422
    elsewhere = {"Origin": "https://example.org"}
    assert copilot_post(client, app_id, "take-over", {"tab_id": TAB}, headers=elsewhere) == 403
    demo = create_app(tmp_path, frontend_dir=tmp_path / "none", demo=True)
    with TestClient(demo, base_url="http://127.0.0.1", headers=dict(client.headers)) as demo_client:
        assert _take(demo_client, app_id)[0] == 403
    assert _row(engine, app_id) == before


def test_the_same_post_again_answers_204_and_changes_nothing(env: Env):
    _, engine, _, client, _ = env
    app_id, _ = _filled(engine, review_problems=None, review_error=FAILED)
    with ThreadPoolExecutor(4) as pool:  # a post sent again before the first one's answer
        answers = list(pool.map(_take, [client] * 4, [app_id] * 4))
    assert answers == [(204, None)] * 4
    with Session(engine) as session, session.begin():  # its Review runs again since
        session.get_one(Application, app_id).review_error = None
    before = _row(engine, app_id)
    cast(Any, client.app).state.clock = lambda: NOON + timedelta(hours=1)
    assert _take(client, app_id) == (204, None)
    assert _row(engine, app_id) == before
    assert moves(engine, app_id) == [("reviewed", "filled", "candidate")]


@pytest.mark.parametrize("state", ["reviewed", "form_checked"])
@pytest.mark.parametrize("first", ["take-over", "validation"])
def test_a_takeover_and_a_validation_at_the_same_moment_one_wins(
    env: Env, monkeypatch: pytest.MonkeyPatch, state: str, first: str
):
    _, engine, _, client, _ = env
    app_id, _ = _filled(engine, state)
    at_its_write, late = threading.Event(), list[Future[tuple[int, Any]]]()

    def validate() -> tuple[int, Any]:
        url = f"/api/applications/{app_id}/validate-and-authorize"
        answer = client.post(url, json={"state": state}, headers=HERE)
        return answer.status_code, answer.json()["detail"] if answer.content else None

    def take_over() -> tuple[int, Any]:
        return _take(client, app_id)

    def then_the_other(real: Callable[..., Any], other: Callable[[], Any]) -> Callable[..., Any]:
        """The first request's move; once it holds the write lock, the other one gets to its own
        write, and waits for this one's commit."""

        def moved(*args: Any, **kw: Any) -> Any:
            change = real(*args, **kw)
            if not late:
                late.append(pool.submit(other))
                assert at_its_write.wait(10)
            return change

        return moved

    def writing(real: Callable[..., Any]) -> Callable[..., Any]:
        def write(*args: Any, **kw: Any) -> Any:
            at_its_write.set()
            return real(*args, **kw)

        return write

    with ThreadPoolExecutor(1) as pool:
        if first == "take-over":
            monkeypatch.setattr(copilot_take_over, "move", then_the_other(move, validate))
            monkeypatch.setattr(validation, "move", writing(move))
            won = take_over()
        else:
            monkeypatch.setattr(validation, "move", then_the_other(move, take_over))
            monkeypatch.setattr(copilot_take_over, "hold_write_lock", writing(hold_write_lock))
            won = validate()
        lost = late[0].result(timeout=20)
    row = _row(engine, app_id)
    why = "validation_stale" if first == "take-over" else copilot_take_over.VALIDATED
    assert (won, lost) == ((204, None), (409, why))
    taken = (row["state"], row["copilot_at"], row["send_authorized_at"])
    assert taken == (("filled", AT, None) if first == "take-over" else ("validated", None, AT))


class _During(FakeBackend):
    """Review's model, clean; then runs before its answer."""

    def __init__(self, then: Callable[[], None]) -> None:
        super().__init__([CLEAN])
        self.then = then

    def run(self, spec: AgentSpec) -> AgentResult:
        self.then()
        return super().run(spec)


@pytest.mark.parametrize("seen", [False, True])
def test_a_review_that_ends_after_the_takeover_never_moves_it_to_reviewed(
    env: Env, monkeypatch: pytest.MonkeyPatch, seen: bool
):
    tmp_path, engine, watch, client, _ = env
    monkeypatch.setattr(copilot_take_over, "WITHIN_S", 0.2)
    app_id, url = _filled(engine, "filled", review_problems=None, review_error=FAILED)
    answers: list[tuple[int, Any]] = []
    backend = _During(lambda: answers.append(_take(client, app_id)))
    runner = AgentRunner(backend)
    if seen:  # the app's own runner knows of the run: the takeover waits for its end
        watch.runner.backend = backend
        runner = watch.runner
    review_in_background(engine, tmp_path, runner, app_id, lambda: NOON)
    assert answers == [(409, copilot_take_over.STILL_WORKING) if seen else (204, None)]
    row = _row(engine, app_id)
    assert (row["state"], row["review_problems"]) == ("filled", None)
    if seen:  # told to end, it failed, where the candidate sees it; the second try works
        assert (row["copilot_at"], row["review_error"]) == (None, "agent review failed: stopped")
        _tick(env)  # and the supervisor starts none
        assert (_runs(engine), _take(client, app_id)) == (["review"], (204, None))
        assert _row(engine, app_id)["review_error"] == "review_stopped"
    else:  # its result was of the form before: the window offers to review it again
        watch.runner.backend = FakeBackend([CLEAN])
        assert copilot_post(client, app_id, "review") == 202
        status = client.get("/api/browser/copilot", params={"url": url}).json()
        assert (status["state"], status["review"], status["problems"]) == ("filled", "done", [])


def _tick(env: Env) -> None:
    tmp_path, engine, watch, _, _ = env
    later = datetime.now(UTC) + timedelta(minutes=3)
    supervisor.tick(engine, tmp_path, watch.runner, lambda: later)


def test_no_agent_starts_on_a_taken_over_application(env: Env, monkeypatch: pytest.MonkeyPatch):
    _, engine, _, client, _ = env
    app_id, url = _filled(engine, review_problems=None, review_error=FAILED)
    retry = supervisor._retry  # pyright: ignore[reportPrivateUsage]

    def taken_over_first(*args: Any) -> None:  # since the tick read it
        assert _take(client, app_id) == (204, None)
        retry(*args)

    monkeypatch.setattr(supervisor, "_retry", taken_over_first)
    _tick(env)
    before = _row(engine, app_id)
    _describe(engine, url, closed_at=AT)
    _tick(env)
    cast(Any, client.app).state.address = "http://127.0.0.1:8000"  # fill_next runs after the answer
    assert client.get("/api/browser/locks").status_code == 200
    page: dict[str, Any] = {"tab_id": TAB, "url": f"{url}/apply", "fields": [FIELDS[2]]}
    code_fill = f"/api/browser/code-fills/{app_id}"
    read = client.post(code_fill, json=page | {"send": True, "google_sign_in": False})
    report = client.post(f"{code_fill}/filled", json={"tab_id": TAB, "actions": []})
    assert (read.status_code, report.status_code) == (409, 409)
    assert (_runs(engine), _row(engine, app_id)) == ([], before)
    for route, body in [("drop", {"reasons": ["offer_closed"]}), ("rescue", None)]:
        answer = client.post(f"/api/applications/{app_id}/{route}", json=body, headers=HERE)
        assert answer.is_success
    _tick(env)
    with Session(engine) as session, session.begin():  # its tab closed: a new click takes it
        session.get_one(Application, app_id).copilot_tab_id = None
    assert click(client, url, tab_id=OTHER).status_code == 202
    _tick(env)
    assert (_runs(engine), _row(engine, app_id)["copilot_taken_over_at"]) == ([], AT)
    with Session(engine) as session:
        assert session.scalars(select(Supervision)).all() == []


def test_the_supervisor_still_works_on_copilots_own_and_on_one_whose_answers_are_reopened(
    env: Env,
):
    _, engine, _, client, _ = env
    (mine, url), _ = _filled(engine), sending_app(engine, fill_count=1, review_error=FAILED)
    assert _take(client, mine) == (204, None)
    _tick(env)
    assert _runs(engine) == ["review"]  # copilot's own, its Review failed
    reopened = client.post(f"/api/applications/{mine}/reopen-answers", headers=HERE)
    _describe(engine, url, closed_at=AT)
    _tick(env)
    assert (reopened.status_code, _row(engine, mine)["state"]) == (204, "drafted")
    assert _runs(engine)[-1] == "supervisor"
