"""The candidate takes a tab over while an agent works on its application (#1455, ADR 0026): its run
ends first, then the tab is theirs, and nothing starts on it again. The real app, SQLite and
migrations; the models are mocked, and answer late, once they were told to end.

Paths of the values a takeover sets or clears: the run's late answer, a run that does not end and
the second try, two posts at once, the next ask for the locks, the supervisor's tick, a restart,
the retries, a paste, a send, a tab closed then a new click, a Review asked again, a fill again, the
answers gate, a Review refused as the takeover commits."""

import threading
from collections.abc import Callable, Generator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from chrome_filling import (
    NO_PROBLEM,
    TAB,
    ask_for_fills,
    checked_application,
    fill_client,
    filled_result,
    open_its_tab,
    opens_its_tab,
    plan_fill,
)
from chrome_reading import (
    CV,
    EXTENSION,
    NAME,
    WHY,
    Chrome,
    add_application,
    form_read,
    get_application,
    read_now,
)
from chrome_reading import engine as engine  # fixture
from code_filling import TAB as COPILOT_TAB
from code_filling import URL as NORTHWIND
from code_filling import start_code_fill, state_moves
from copilot_sending import copilot_post
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentSpec
from applai.apply import copilot, copilot_take_over
from applai.control import supervisor
from applai.database import hold_write_lock
from applai.form import code_fields, filling, review_form
from applai.models import AgentRun, Application, Label, Offer
from applai.pipeline import review
from applai.profile import load_profile

OLD_TAB = 55  # another tab, of a fill or a read before
FILLED = {"filled_fields": [{"field": 0, "value": "Jeanne Dupont"}], "fill_count": 1}


class Working(Chrome):
    """The models: the run of agent goes on until it is told to end, then answers as if it had
    succeeded; deaf, it is not over until the test says so (over)."""

    def __init__(
        self,
        agent: str,
        *results: AgentResult,
        during: Callable[[Path], None] | None = None,
        deaf: bool = False,
    ) -> None:
        super().__init__(*results, during=during)
        self.agent, self.deaf = agent, deaf
        self.at_work, self.over = threading.Event(), threading.Event()

    def run(self, spec: AgentSpec) -> AgentResult:
        if spec.name == self.agent and not self.over.is_set():
            self.at_work.set()
            assert self.over.wait(20)
        return super().run(spec)

    def stop(self, spec: AgentSpec) -> None:
        if not self.deaf and spec.name == self.agent:
            self.over.set()


@pytest.fixture(autouse=True)
def data(candidate_dir: Path, profile_with_cv: None) -> None:
    """The fictional candidate's profile, with a CV, in the app's data directory."""


@contextmanager
def working(backend: Working, start: Callable[[], object]) -> Generator[None]:
    """start, in another request, runs the agent, which is at work in the block."""
    with ThreadPoolExecutor(1) as pool:
        started = pool.submit(start)
        try:
            assert backend.at_work.wait(20)
            yield
        finally:
            backend.over.set()
        started.result(20)


def take(client: TestClient, aid: int, tab: int = TAB) -> tuple[int, Any]:
    url = f"/api/browser/copilot/{aid}/take-over"
    answer = client.post(url, json={"tab_id": tab}, headers=EXTENSION)
    return answer.status_code, answer.json()["detail"] if answer.content else None


def runs(engine: Engine) -> list[tuple[str, str]]:
    with Session(engine) as session:
        found = select(AgentRun).order_by(AgentRun.id)
        return [(run.agent, run.outcome) for run in session.scalars(found)]


def errors(engine: Engine, aid: int) -> set[str | None]:
    app = get_application(engine, aid)
    return {app.form_agent_error, app.form_url_error, app.draft_error, app.fill_error, app.cv_error}


def lock(client: TestClient) -> list[tuple[int, bool, bool]]:
    """The tabs the extension locks: whether each is copilot's, and an agent works in it."""
    listed = client.get("/api/browser/locks", headers=EXTENSION).json()
    return [(one["tab_id"], one.get("copilot", False), one.get("working", False)) for one in listed]


def taken_and_left_alone(client: TestClient, engine: Engine, aid: int, tab: int = TAB) -> None:
    """The tab is the candidate's, where their click passes (ADR 0024), with no failure said;
    whatever starts an agent by itself, or tries one again, leaves the application as it is."""
    app = get_application(engine, aid)
    assert (app.copilot_tab_id, app.copilot_taken_over_at is not None) == (tab, True)
    assert (errors(engine, aid), app.fill_again_at) == ({None}, None)
    ran, state = runs(engine), app.state
    s = cast(Any, client.app).state
    later = datetime.now(UTC) + timedelta(minutes=5)
    for _ in range(2):
        assert lock(client) == [(tab, True, False)]  # then starts the next fill
        supervisor.tick(engine, s.data_dir, s.watch.runner, lambda: later)
    api = f"/api/applications/{aid}"
    if state != "filled":
        assert client.put(f"{api}/form-url", json={"url": NORTHWIND}).status_code == 409
        for route in ("draft", "fill", "read-again", "retry-capture", "resume-capture", "review"):
            assert client.post(f"{api}/{route}").status_code == 409, route
    [row] = [row for rows in client.get("/api/applications").json().values() for row in rows]
    assert (row["cause"], row["blocked"], row["running"]) == (None, None, None)
    assert (runs(engine), get_application(engine, aid).state) == (ran, state)
    with TestClient(client.app):  # applAI starts again
        after = get_application(engine, aid)
        assert (after.state, errors(engine, aid), after.review_error) == (
            state,
            {None},
            app.review_error,
        )


def sent_from(client: TestClient, engine: Engine, aid: int) -> list[tuple[str, str]]:
    """The candidate's send, recorded once: its labels."""
    body = {"fields": [{"label": NAME["label"], "value": "Jeanne Dupont"}]}
    for _ in range(2):
        assert copilot_post(client, aid, "sent", body, headers=EXTENSION) == 204
    assert state_moves(engine, aid)[-1][1:] == ("sent", "candidate")
    with Session(engine) as session:
        labels = session.scalars(select(Label).where(Label.application_id == aid))
        return [(label.level, label.decision) for label in labels]


def test_the_form_filler_s_run_ends_and_its_tab_is_the_candidate_s(tmp_path: Path, engine: Engine):
    backend = Working("form_filler", filled_result(), during=opens_its_tab(engine))
    with fill_client(tmp_path, backend) as client:
        aid = checked_application(engine)
        plan_fill(client, aid)
        with working(backend, lambda: ask_for_fills(client)):
            assert take(client, aid) == (204, None)
            app = get_application(engine, aid)
            assert (runs(engine), app.filled_fields) == ([("form_filler", "stopped")], None)
        app = get_application(engine, aid)  # its late answer wrote nothing
        assert (app.state, app.filled_fields, app.fill_count) == ("answers_checked", None, 0)
        taken_and_left_alone(client, engine, aid)
        [shown] = client.get(f"/api/applications/{aid}/trace").json()["steps"]
        assert (shown["agent"], shown["outcome"]) == ("form_filler", "stopped")
        assert sent_from(client, engine, aid) == [("application", "sent")]


def test_the_form_reader_s_run_ends_and_its_tab_is_the_candidate_s(tmp_path: Path, engine: Engine):
    backend = Working("form_reader", form_read(NAME, CV), during=opens_its_tab(engine))
    with fill_client(tmp_path, backend) as client:
        aid = add_application(engine, form_url=None, form_url_error="form_link_not_found")
        with working(backend, lambda: read_now(client, aid)):
            assert take(client, aid, OLD_TAB) == (409, copilot_take_over.OTHER_TAB)
            assert not backend.over.is_set()  # a refusal ends no run
            assert take(client, aid) == (204, None)
        app = get_application(engine, aid)
        assert (app.state, app.form_fields) == ("created", None)
        assert runs(engine) == [("form_reader", "stopped")]
        taken_and_left_alone(client, engine, aid)
        assert sent_from(client, engine, aid) == [("application", "sent")]


def test_review_s_run_ends_said_stopped_and_not_failed_until_the_candidate_asks_for_it(
    tmp_path: Path, engine: Engine
):
    results = filled_result(), NO_PROBLEM, NO_PROBLEM
    backend = Working("review", *results, during=opens_its_tab(engine))
    with fill_client(tmp_path, backend) as client:
        aid = checked_application(engine)
        plan_fill(client, aid)
        with working(backend, lambda: ask_for_fills(client)):
            assert take(client, aid) == (204, None)
        app = get_application(engine, aid)
        assert (app.state, app.review_problems) == ("filled", None)
        taken_and_left_alone(client, engine, aid)
        assert client.get(f"/api/applications/{aid}/review").json()["review_error"] is None

        def status() -> dict[str, Any]:
            with Session(engine) as session:
                url = session.scalars(select(Offer.url)).one()
            return client.get("/api/browser/copilot", params={"url": url}).json()

        shown = status()
        assert (shown["taken_over"], shown["by_code"], shown["review"]) == (True, False, "stopped")
        assert shown["failed"] is None
        assert copilot_post(client, aid, "review", headers=EXTENSION) == 202
        assert (status()["review"], status()["state"]) == ("done", "filled")
        assert ("application", "validated") in sent_from(client, engine, aid)


def test_drafting_s_run_ends_in_the_tab_the_form_was_read_in(tmp_path: Path, engine: Engine):
    """The form_reader's tab stays locked by the extension once it is read (form_captured)."""
    read = form_read(NAME, CV, WHY)
    backend = Working("drafting", read, read, during=opens_its_tab(engine))
    with fill_client(tmp_path, backend) as client:
        aid = add_application(engine, form_url=None, form_url_error="form_link_not_found")
        with working(backend, lambda: read_now(client, aid)):
            assert get_application(engine, aid).lock_tab is None
            assert take(client, aid) == (204, None)
        assert get_application(engine, aid).state == "form_captured"
        assert runs(engine) == [("form_reader", "ok"), ("drafting", "stopped")]
        taken_and_left_alone(client, engine, aid)


@pytest.mark.parametrize("state", ["created", "form_captured", "drafted", "answers_checked"])
def test_at_each_state_before_filled_with_no_agent_at_work_the_tab_is_taken(
    tmp_path: Path, engine: Engine, state: str
):
    values: dict[str, Any] = {"form_fields": [NAME, CV], "read_tab": TAB}
    values |= {"form_agent_error": "form_agent_failed", "fill_error": "fill_agent_failed"}
    with fill_client(tmp_path, Chrome()) as client:
        aid = add_application(engine, state=state, **values)
        assert take(client, aid) == (204, None)
        assert (get_application(engine, aid).state, state_moves(engine, aid)) == (state, [])
        taken_and_left_alone(client, engine, aid)


@pytest.mark.parametrize("deaf", [False, True])
def test_in_a_copilot_tab_a_run_that_does_not_end_frees_nothing_and_a_second_try_works(
    tmp_path: Path, engine: Engine, monkeypatch: pytest.MonkeyPatch, deaf: bool
):
    monkeypatch.setattr(copilot_take_over, "WITHIN_S", 0.3 if deaf else 10)
    backend = Working("form_reader", form_read(NAME, CV), deaf=deaf)
    with fill_client(tmp_path, backend) as client:
        with working(backend, lambda: start_code_fill(client, code_fill=None)):
            aid = 1
            with Session(engine) as session, session.begin():  # as its hook posts it
                session.get_one(Application, aid).lock_tab = COPILOT_TAB
            assert lock(client) == [(COPILOT_TAB, True, True)]
            if deaf:
                assert take(client, aid, COPILOT_TAB) == (409, copilot_take_over.STILL_WORKING)
                assert lock(client) == [(COPILOT_TAB, True, True)]
                assert get_application(engine, aid).copilot_taken_over_at is None
            else:
                assert take(client, aid, COPILOT_TAB) == (204, None)
        if deaf:  # over since, it failed where the candidate sees it, and nothing read is kept
            app = get_application(engine, aid)
            assert (app.form_agent_error, app.form_fields) == ("form_agent_failed", None)
            assert take(client, aid, COPILOT_TAB) == (204, None)
        assert runs(engine) == [("form_reader", "stopped")]
        taken_and_left_alone(client, engine, aid, COPILOT_TAB)


def test_two_takeovers_at_once_while_the_agent_works_take_it_once(tmp_path: Path, engine: Engine):
    backend = Working("review", filled_result(), during=opens_its_tab(engine))
    with fill_client(tmp_path, backend) as client:
        aid = checked_application(engine)
        plan_fill(client, aid)
        with (
            working(backend, lambda: ask_for_fills(client)),
            ThreadPoolExecutor(3) as pool,
        ):
            assert list(pool.map(take, [client] * 3, [aid] * 3)) == [(204, None)] * 3
        assert state_moves(engine, aid) == [("answers_checked", "filled", "filling")]
        taken_and_left_alone(client, engine, aid)


def _reviewed(engine: Engine) -> int:
    """A form filled and reviewed, in OLD_TAB."""
    now = datetime.now(UTC).replace(tzinfo=None)
    values: dict[str, Any] = {"form_fields": [NAME, CV], "review_problems": [], **FILLED}
    values |= {"lock_tab": OLD_TAB, "lock_set_at": now, "read_in_chrome_at": now, "fill_plan": []}
    return add_application(engine, state="reviewed", **values)


@pytest.mark.parametrize(("tab", "state"), [(TAB, "drafted"), (OLD_TAB, "filled")])
@pytest.mark.parametrize("agent", ["form_filler", "form_reader"])
def test_while_a_filled_form_is_filled_or_read_again_only_its_filled_tab_counts_as_filled(
    tmp_path: Path, engine: Engine, agent: str, tab: int, state: str
):
    """The agent's new tab, not filled yet, or the one filled before."""
    # In the old tab, the filler's hook could not post its own yet: the lock is still the old one's.
    unposted = agent == "form_filler" and tab == OLD_TAB
    during = open_its_tab if unposted else opens_its_tab(engine)
    backend = Working(agent, filled_result(), form_read(NAME, CV), during=during)
    with fill_client(tmp_path, backend) as client:
        aid = _reviewed(engine)

        def again() -> None:
            if agent == "form_filler":
                assert client.post(f"/api/applications/{aid}/fill-again").status_code == 204
                ask_for_fills(client)
            else:
                assert client.post(f"/api/applications/{aid}/read-again").status_code == 202

        with working(backend, again):
            if agent == "form_reader":  # as its hook posts it: beside the filled tab's lock
                with Session(engine) as session, session.begin():
                    app = session.get_one(Application, aid)
                    app.lock_tab = OLD_TAB
                url = f"/api/browser/locks/{aid}"
                assert client.post(url, json={"tab_id": TAB}, headers=EXTENSION).is_success
            assert take(client, aid, tab) == (204, None)
        app = get_application(engine, aid)
        assert (app.state, app.filled_fields) == (
            state,
            FILLED["filled_fields"] if state == "filled" else None,
        )
        taken_and_left_alone(client, engine, aid, tab)


@pytest.mark.parametrize(
    ("state", "starts"),
    [("created", "form_reader"), ("form_captured", "drafting"), ("answers_checked", None)],
)
def test_a_new_click_once_the_tab_taken_over_closed_starts_what_was_ended(
    tmp_path: Path, engine: Engine, state: str, starts: str | None
):
    backend = Chrome()
    with fill_client(tmp_path, backend) as client:
        aid = add_application(engine, NORTHWIND, state=state, form_fields=None, read_tab=TAB)
        with Session(engine) as session, session.begin():
            app = session.get_one(Application, aid)
            app.form_fields = None if state == "created" else [NAME, CV, WHY]
            session.get_one(Offer, app.offer_id).url = NORTHWIND
        assert take(client, aid) == (204, None)
        closed = client.post(
            f"/api/browser/locks/{aid}/failure", json={"tab_id": TAB}, headers=EXTENSION
        )
        assert (closed.status_code, take(client, aid)) == (204, (409, copilot.TAB_CLOSED))
        assert start_code_fill(client, code_fill=None) == aid
        app = get_application(engine, aid)
        assert (app.copilot_taken_over_at, app.copilot_tab_id) == (None, COPILOT_TAB)
        ran = [spec.name for spec in backend.specs]
        assert starts in ran if starts else app.fill_plan is not None


def _on_northwind(engine: Engine, **values: Any) -> int:
    """An application whose tab may be taken over, its offer the one start_code_fill clicks."""
    aid = add_application(engine, read_tab=TAB, **values)
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, aid).offer_id
        session.get_one(Offer, offer_id).url = NORTHWIND
    return aid


def _click_again(client: TestClient, aid: int) -> None:
    """The tab taken over is closed, then the candidate clicks on the offer again."""
    url = f"/api/browser/locks/{aid}/failure"
    assert client.post(url, json={"tab_id": TAB}, headers=EXTENSION).status_code == 204
    assert start_code_fill(client, code_fill=None) == aid


@pytest.mark.parametrize("unconfirmed", [False, True])
def test_a_copilot_form_filled_again_in_a_new_tab_goes_back_to_drafted(
    tmp_path: Path, engine: Engine, unconfirmed: bool
):
    """Filled in a tab since closed, a new click fills it again: the new tab is half filled. A send
    left unconfirmed in the closed tab is still asked about."""
    backend = Working("form_filler", filled_result(), during=opens_its_tab(engine))
    now = datetime.now(UTC).replace(tzinfo=None)
    values: dict[str, Any] = {"form_fields": [NAME, CV], "fill_plan": [], "review_problems": []}
    values |= {"copilot_at": now, "copilot_tab_id": TAB, "copilot_language": "fr", "lock_tab": TAB}
    values |= {"copilot_photo": "auto", "lock_set_at": now, "read_in_chrome_at": now, **FILLED}
    values |= {"copilot_send_unconfirmed_at": now if unconfirmed else None}
    with fill_client(tmp_path, backend) as client:
        aid = _on_northwind(engine, state="filled", **values)
        _click_again(client, aid)
        app = get_application(engine, aid)
        assert (app.copilot_tab_id, app.fill_again_at is not None) == (COPILOT_TAB, True)
        with working(backend, lambda: ask_for_fills(client)):
            assert take(client, aid, COPILOT_TAB) == (204, None)
        app = get_application(engine, aid)
        assert (app.state, app.filled_fields, app.review_problems) == ("drafted", None, None)
        assert (app.copilot_send_unconfirmed_at is not None) == unconfirmed
        taken_and_left_alone(client, engine, aid, COPILOT_TAB)
        assert sent_from(client, engine, aid) == [("application", "sent")]


def test_a_form_with_no_url_is_read_by_a_new_click_after_a_takeover(tmp_path: Path, engine: Engine):
    """LinkedIn's Easy Apply: why it has no URL is no error of a run ended, and says to read it."""
    backend = Chrome(form_read(NAME, CV))
    with fill_client(tmp_path, backend) as client:
        aid = _on_northwind(engine, form_url=None, form_url_error="linkedin_no_link")
        assert take(client, aid) == (204, None)
        [row] = [row for rows in client.get("/api/applications").json().values() for row in rows]
        assert (row["cause"], row["blocked"]) == (None, None)  # nothing to paste: it is theirs
        ask_for_fills(client)
        assert backend.specs == []
        _click_again(client, aid)
        assert "form_reader" in [spec.name for spec in backend.specs]
        assert get_application(engine, aid).form_fields is not None


def test_the_answers_gate_is_refused_after_a_takeover_until_a_new_click(
    tmp_path: Path, engine: Engine
):
    with fill_client(tmp_path, Chrome()) as client:
        aid = _on_northwind(engine, state="drafted", form_fields=[NAME, CV])
        assert take(client, aid) == (204, None)
        for _ in range(2):
            refused = client.post(f"/api/applications/{aid}/answers-checked")
            assert (refused.status_code, refused.json()["detail"]) == (409, "taken_over")
        assert get_application(engine, aid).state == "drafted"
        taken_and_left_alone(client, engine, aid)
        _click_again(client, aid)
        app = get_application(engine, aid)
        assert (app.state, app.fill_plan is not None) == ("answers_checked", True)


def test_a_review_refused_as_the_takeover_commits_reads_as_stopped_and_a_retry_works(
    tmp_path: Path, engine: Engine, candidate_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    """Queued before, it is refused while the takeover writes, and records it once it wrote."""
    backend = Chrome(NO_PROBLEM, NO_PROBLEM)
    refused, reviews = threading.Event(), list[Future[None]]()
    values: dict[str, Any] = {"form_fields": [NAME, CV], "fill_plan": [], **FILLED}
    with fill_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = add_application(engine, state="filled", lock_tab=TAB, **values)
        runner = cast(Any, client.app).state.watch.runner

        def taking(session: Session) -> None:
            hold_write_lock(session)
            args = engine, candidate_dir, runner, aid, lambda: datetime.now(UTC)
            reviews.append(pool.submit(review.review_in_background, *args))
            assert refused.wait(20)

        def recording(session: Session) -> None:
            refused.set()
            hold_write_lock(session)

        monkeypatch.setattr(copilot_take_over, "hold_write_lock", taking)
        monkeypatch.setattr(review_form, "hold_write_lock", recording)
        assert take(client, aid) == (204, None)
        reviews[0].result(20)
        assert (get_application(engine, aid).review_error, backend.specs) == ("review_stopped", [])
        assert copilot_post(client, aid, "review", headers=EXTENSION) == 202
        app = get_application(engine, aid)
        assert (app.review_error, app.review_problems is not None) == (None, True)


def test_a_takeover_while_the_fill_is_planned_waits_for_the_plan_and_starts_no_form_filler(
    tmp_path: Path, engine: Engine, monkeypatch: pytest.MonkeyPatch
):
    """Planning is code alone for a while (the CV is rendered): no agent runs, yet one may."""
    monkeypatch.setattr(copilot_take_over, "WITHIN_S", 0.3)
    at_work, over = threading.Event(), threading.Event()
    real = code_fields.by_code

    def slow(*args: Any, **kwargs: Any) -> Any:
        at_work.set()
        assert over.wait(20)
        return real(*args, **kwargs)

    monkeypatch.setattr("applai.form.filling.by_code", slow)
    backend = Chrome()
    with fill_client(tmp_path, backend) as client:
        aid = checked_application(engine)
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).read_tab = TAB
        with ThreadPoolExecutor(1) as pool:
            planned = pool.submit(plan_fill, client, aid)
            try:
                assert at_work.wait(20)
                assert take(client, aid) == (409, copilot_take_over.STILL_WORKING)
                assert get_application(engine, aid).copilot_taken_over_at is None
            finally:
                over.set()
            planned.result(20)
        assert take(client, aid) == (204, None)
        taken_and_left_alone(client, engine, aid)
        assert backend.specs == []


@pytest.mark.parametrize(
    ("state", "stage", "error"),
    [("answers_checked", "filling", "fill_error"), ("filled", "review", "review_error")],
)
def test_a_stage_asked_while_the_runs_are_ended_does_not_begin_and_a_retry_works(
    tmp_path: Path, engine: Engine, candidate_dir: Path, state: str, stage: str, error: str
):
    backend = Chrome(NO_PROBLEM, NO_PROBLEM)
    values: dict[str, Any] = {"form_fields": [NAME, CV], "fill_plan": []}
    values |= FILLED if state == "filled" else {}
    with fill_client(tmp_path, backend) as client:
        aid = add_application(engine, state=state, **values)
        runner = cast(Any, client.app).state.watch.runner
        run: Callable[..., object] = filling.plan_fill if stage == "filling" else review.review_form
        args = runner, engine, candidate_dir, aid, load_profile(candidate_dir), datetime.now
        with runner.ended(aid, 1), pytest.raises(AgentError):
            run(*args)
        app = get_application(engine, aid)
        assert (app.state, getattr(app, error)) == (state, f"agent {stage} failed: stopped")
        assert backend.specs == []
        run(*args)
        assert getattr(get_application(engine, aid), error) is None
