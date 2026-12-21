"""On copilot, CV tailoring starts at the click, beside the form's read and Drafting, under its own
lock; its CV is served once it ends, a failure is kept as cv_error, and the plan waits for it
(#1094). Outside copilot, Drafting still tailors the CV. In the real app on a real database; the
models are mocked."""

import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from chrome_reading import EXTENSION, chrome_app, get_application
from code_filling import FORM, NOON, URL, post_form, start_code_fill
from demo_cv import FRENCH, demo_cv_sources
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_copilot_gate import DRAFTED, _copilot  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_cv_tailoring import BULLETS, _change, _tailored, _text  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_fast_apply_gates import SUPPORTED  # type: ignore[import-not-found]

from applai.agents import (
    AgentError,
    AgentResult,
    AgentRunner,
    AgentSpec,
    FailureKind,
    FakeBackend,
    Usage,
)
from applai.models import AgentRun, Application, CvChange, DraftAnswer, Offer
from applai.pipeline.drafting import draft_application
from applai.profile import load_profile
from applai.trace import RUNNING, interrupt_runs

TAILORING, DRAFTING, JUDGE = "cv_tailoring", "drafting", "drafting_judge"
HEADLINE = "Analytics engineer"  # the tailored title line, _tailored's
TAILORED = _tailored(_change("reorder", BULLETS, order=[2, 0, 1]))
FAILED = AgentError(TAILORING, FailureKind.TIMEOUT)
WHY = [{"text": "Je prévois les délais de livraison de 120 entrepôts.", "facts": ["F3"]}]
ANSWERED = AgentResult(output={"answers": {"5": WHY}}, usage=Usage(model="claude-opus-5-5"))
VERDICTS = {"verdicts": [{"supported": True, "reason": None}]}
JUDGED = AgentResult(output=VERDICTS, usage=Usage(model="claude-haiku-5-5"))


class _Models:
    """The models, each agent answering its own results in order; a held agent's runs wait until
    it is freed."""

    def __init__(self, *held: str, tailoring: list[AgentResult | Exception] | None = None) -> None:
        self.results: dict[str, deque[AgentResult | Exception]] = {
            TAILORING: deque(tailoring or [TAILORED]),
            DRAFTING: deque([ANSWERED]),
            JUDGE: deque([JUDGED]),
        }
        self.reached = {name: threading.Event() for name in held}
        self.free = {name: threading.Event() for name in held}
        self.names: list[str] = []
        self._lock = threading.Lock()

    def run(self, spec: AgentSpec) -> AgentResult:
        with self._lock:
            self.names.append(spec.name)
            left = self.results.get(spec.name)
            result = left.popleft() if left else LookupError(f"no result for {spec.name}")
        if spec.name in self.free:
            self.reached[spec.name].set()
            self.free[spec.name].wait(30)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def engine(scanned_engine: Engine, tmp_path: Path) -> Engine:
    """The demo profile with its French CV source: CV tailoring runs."""
    write_profile_without_cv_sources(tmp_path)
    demo_cv_sources(tmp_path, "fr")
    return scanned_engine


def _client(tmp_path: Path, backend: _Models) -> TestClient:
    return TestClient(
        chrome_app(tmp_path, backend, clock=lambda: NOON), base_url="http://127.0.0.1"
    )


def _cv(client: TestClient, aid: int) -> str:
    served = client.get(f"/api/applications/{aid}/files/cv")
    assert served.status_code == 200, served.text
    return _text(served.content)


def _runs(engine: Engine, aid: int) -> dict[str, AgentRun]:
    with Session(engine) as session:
        query = select(AgentRun).where(AgentRun.application_id == aid).order_by(AgentRun.id)
        return {run.agent: run for run in session.scalars(query)}


def _statuses(engine: Engine, model: type[CvChange] | type[DraftAnswer], aid: int) -> list[str]:
    with Session(engine) as session:
        return list(session.scalars(select(model.status).where(model.application_id == aid)))


def _until(done: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not done():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def _while_drafting(
    tmp_path: Path, backend: _Models, look: Callable[[TestClient, int], Any]
) -> Any:
    """Click, then post the form's read: what look sees while Drafting's run is held."""
    with _client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = start_code_fill(client)
        read = pool.submit(post_form, client, aid)
        try:
            assert backend.reached[DRAFTING].wait(10)
            seen = look(client, aid)
        finally:
            backend.free[DRAFTING].set()
        read.result(30)
    return seen


def _overlapping(
    tmp_path: Path,
    engine: Engine,
    backend: _Models,
    during: Callable[[TestClient, int, "Future[Any]"], Any],
) -> tuple[int, Any]:
    """Click with tailoring held, post the form's read, and once Drafting passed the answers
    gate: the application and what during sees, before tailoring is freed."""
    with _client(tmp_path, backend) as client, ThreadPoolExecutor(2) as pool:
        click = pool.submit(start_code_fill, client)
        try:
            assert backend.reached[TAILORING].wait(10)
            with Session(engine) as session:
                aid = session.scalars(select(Application.id)).one()
            read = pool.submit(post_form, client, aid)
            _until(lambda: get_application(engine, aid).state == "answers_checked")
            seen = during(client, aid, read)
        finally:
            backend.free[TAILORING].set()
        assert (click.result(30), read.result(30).status_code) == (aid, 200)
        return aid, (seen, _cv(client, aid))


def test_a_click_starts_cv_tailoring_no_later_than_drafting(tmp_path: Path, engine: Engine):
    runs = _while_drafting(tmp_path, _Models(DRAFTING), lambda _, aid: _runs(engine, aid))

    assert runs[DRAFTING].outcome == RUNNING
    assert runs[TAILORING].started_at <= runs[DRAFTING].started_at


def test_the_tailored_cv_is_served_before_drafting_ends(tmp_path: Path, engine: Engine):
    served = _while_drafting(tmp_path, _Models(DRAFTING), _cv)

    assert HEADLINE in served


def test_tailoring_and_drafting_overlapping_lose_neither_runs_data_and_the_plan_waits(
    tmp_path: Path, engine: Engine
):
    def waiting(_: TestClient, aid: int, read: "Future[Any]") -> bool:
        with pytest.raises(TimeoutError):  # the plan waits for the tailoring
            read.result(3)
        return get_application(engine, aid).fill_plan is None

    aid, (waited, served) = _overlapping(tmp_path, engine, _Models(TAILORING), waiting)

    application = get_application(engine, aid)
    assert waited and application.fill_plan
    assert (application.state, application.cv_headline, application.cv_photo) == (
        "answers_checked",
        HEADLINE,
        "without",
    )
    assert (application.cv_error, application.draft_error) == (None, None)
    assert _statuses(engine, CvChange, aid) == ["accepted"]
    assert _statuses(engine, DraftAnswer, aid) == ["accepted"]
    assert HEADLINE in served  # the plan rendered the tailored CV


def test_a_failed_tailoring_is_shown_the_fill_goes_on_untailored_and_a_retry_click_runs_once(
    tmp_path: Path, engine: Engine
):
    backend = _Models(tailoring=[FAILED, TAILORED])

    with _client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        post_form(client, aid)  # Drafting, the gate and the plan, with the untailored CV
        status = client.get("/api/browser/copilot", params={"url": URL}, headers=EXTENSION)
        untailored = _cv(client, aid)
        failed = get_application(engine, aid)
        assert start_code_fill(client) == aid  # the retry
        retried = _cv(client, aid)

    assert (status.json()["state"], status.json()["cv_error"]) == ("answers_checked", str(FAILED))
    assert (failed.draft_error, failed.cv_photo, failed.fill_plan is not None) == (None, None, True)
    assert HEADLINE not in untailored
    assert [backend.names.count(name) for name in (TAILORING, DRAFTING)] == [2, 1]
    application = get_application(engine, aid)
    assert (application.cv_error, application.cv_headline) == (None, HEADLINE)
    assert _statuses(engine, CvChange, aid) == ["accepted"]
    assert HEADLINE in retried


def test_a_click_retrying_drafting_and_tailoring_tailors_first_and_drafting_plans_after_it(
    tmp_path: Path, engine: Engine
):
    backend = _Models(tailoring=[FAILED, TAILORED])
    backend.results[DRAFTING].appendleft(AgentError(DRAFTING, FailureKind.OVERLOADED))

    with _client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        post_form(client, aid)  # Drafting fails too
        failed = get_application(engine, aid)
        assert (
            start_code_fill(client) == aid
        )  # its tasks: tailoring, then Drafting, which waits for it

    application = get_application(engine, aid)
    assert (failed.cv_error, failed.state) == (str(FAILED), "form_captured")
    assert (application.state, application.draft_error, application.cv_error) == (
        "answers_checked",
        None,
        None,
    )
    assert (application.cv_headline, application.fill_plan is not None) == (HEADLINE, True)
    assert [backend.names.count(name) for name in (TAILORING, DRAFTING)] == [2, 2]


def test_a_second_click_while_the_cv_is_tailored_starts_no_second_run(
    tmp_path: Path, engine: Engine
):
    backend = _Models(TAILORING)

    with _client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        first = pool.submit(start_code_fill, client)
        try:
            assert backend.reached[TAILORING].wait(10)
            second = start_code_fill(client)
        finally:
            backend.free[TAILORING].set()
        assert first.result(30) == second

    assert backend.names == [TAILORING]
    assert (
        get_application(engine, second).cv_headline,
        get_application(engine, second).cv_error,
    ) == (HEADLINE, None)


def test_a_reopen_while_the_early_tailoring_runs_is_refused_by_its_lock(
    tmp_path: Path, engine: Engine
):
    def reopen(client: TestClient, aid: int, _: "Future[Any]") -> int:
        return client.post(f"/api/applications/{aid}/reopen-answers").status_code

    backend = _Models(TAILORING)
    aid, (reopened, served) = _overlapping(tmp_path, engine, backend, reopen)

    assert reopened == 409
    assert backend.names.count(TAILORING) == 1
    assert (get_application(engine, aid).state, HEADLINE in served) == ("answers_checked", True)


def test_a_reopen_after_a_failed_tailoring_tailors_again_and_clears_its_error(
    tmp_path: Path, engine: Engine
):
    backend = _Models(tailoring=[FAILED, TAILORED])

    with _client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        post_form(client, aid)
        reopened = client.post(f"/api/applications/{aid}/reopen-answers").status_code

    application = get_application(engine, aid)
    assert reopened == 204
    assert (application.state, application.cv_error) == ("drafted", None)
    assert application.cv_headline == HEADLINE
    assert backend.names.count(TAILORING) == 2


def test_a_click_taking_over_an_application_not_drafted_yet_tailors_its_cv(
    tmp_path: Path, engine: Engine
):
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=URL, title="Data engineer", company="Northwind")
        offer.description, offer.state = FRENCH, "accepted"
        session.add(offer)
        session.flush()
        captured = {"state": "form_captured", "form_url": URL, "form_fields": FORM}
        session.add(Application(user_id=1, offer_id=offer.id, **captured))
    backend = _Models()

    with _client(tmp_path, backend) as client:
        aid = start_code_fill(client)

    assert backend.names == [TAILORING]
    assert get_application(engine, aid).cv_headline == HEADLINE
    assert _statuses(engine, CvChange, aid) == ["accepted"]


def test_outside_copilot_drafting_still_tailors_the_cv(tmp_path: Path, engine: Engine):
    unset = ("copilot_at", "copilot_tab_id", "copilot_language", "copilot_photo")
    aid = _copilot(engine, **dict.fromkeys(unset))
    backend = FakeBackend([DRAFTED, SUPPORTED, TAILORED])

    draft_application(AgentRunner(backend), engine, aid, load_profile(tmp_path), tmp_path)

    assert [spec.name for spec in backend.specs] == [DRAFTING, JUDGE, TAILORING]
    assert (get_application(engine, aid).state, get_application(engine, aid).cv_headline) == (
        "drafted",
        HEADLINE,
    )
    assert _statuses(engine, CvChange, aid) == ["pending"]


def test_a_restart_during_the_early_tailoring_keeps_its_cv_error_beside_the_stage_error(
    tmp_path: Path, engine: Engine
):
    def restart(_: TestClient, aid: int, __: "Future[Any]") -> Application:
        interrupt_runs(engine)
        return get_application(engine, aid)

    backend = _Models(TAILORING)
    _, (stopped, _) = _overlapping(tmp_path, engine, backend, restart)

    assert (stopped.state, stopped.cv_error) == ("answers_checked", "interrupted_tailoring")
    assert stopped.fill_error == "interrupted_filling"


def test_a_restart_during_draftings_tailoring_outside_copilot_leaves_no_cv_error(
    tmp_path: Path, engine: Engine
):
    unset = ("copilot_at", "copilot_tab_id", "copilot_language", "copilot_photo")
    aid = _copilot(engine, **dict.fromkeys(unset))
    backend = _Models(TAILORING)
    backend.results[DRAFTING], backend.results[JUDGE] = deque([DRAFTED]), deque([SUPPORTED])
    runner, profile = AgentRunner(backend), load_profile(tmp_path)

    with ThreadPoolExecutor(1) as pool:
        drafting = pool.submit(draft_application, runner, engine, aid, profile, tmp_path)
        try:
            assert backend.reached[TAILORING].wait(10)
            interrupt_runs(engine)
            stopped = get_application(engine, aid)
        finally:
            backend.free[TAILORING].set()
        drafting.result(30)

    assert (stopped.cv_error, stopped.draft_error) == (None, "interrupted_drafting")
    assert _runs(engine, aid)[TAILORING].outcome != RUNNING
