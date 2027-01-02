"""On copilot, CV tailoring starts at the click, beside the form's read and Drafting, under its own
lock; its CV is served once it ends, a failure is kept as cv_error, and the plan waits for it
(#1094). Outside copilot, Drafting still tailors the CV. In the real app on a real database; the
models are mocked."""

import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from chrome_reading import EXTENSION, get_application
from code_filling import FORM, NOON, TAB, URL, post_form, start_code_fill
from cv_tailoring import flat_text
from demo_cv import FRENCH
from drafted_copilot import DRAFTED, copilot_application
from early_cv_runs import (
    DRAFTING,
    FAILED,
    HEADLINE,
    JUDGE,
    TAILORED,
    TAILORING,
    Models,
    agent_runs,
    chrome_client,
    statuses,
)
from early_cv_runs import engine as engine  # fixture
from fast_apply_forms import SUPPORTED
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import (
    AgentError,
    AgentRunner,
    AgentSpec,
    FailureKind,
    FakeBackend,
)
from applai.models import Application, CvChange, DraftAnswer, Offer
from applai.orchestrator import Actor, ApplicationState, move
from applai.pipeline.drafting import draft_application
from applai.profile import load_profile
from applai.trace import RUNNING, interrupt_runs


def _cv(client: TestClient, aid: int) -> str:
    served = client.get(f"/api/applications/{aid}/files/cv")
    assert served.status_code == 200, served.text
    return flat_text(served.content)


def _until(done: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not done():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def _while_drafting(tmp_path: Path, backend: Models, look: Callable[[TestClient, int], Any]) -> Any:
    """Click, then post the form's read: what look sees while Drafting's run is held."""
    with chrome_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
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
    backend: Models,
    during: Callable[[TestClient, int, "Future[Any]"], Any],
) -> tuple[int, Any]:
    """Click with tailoring held, post the form's read, and once Drafting passed the answers
    gate: the application and what during sees, before tailoring is freed."""
    with chrome_client(tmp_path, backend) as client, ThreadPoolExecutor(2) as pool:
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
    runs = _while_drafting(tmp_path, Models(DRAFTING), lambda _, aid: agent_runs(engine, aid))

    assert runs[DRAFTING].outcome == RUNNING
    assert runs[TAILORING].started_at <= runs[DRAFTING].started_at


def test_the_tailored_cv_is_served_before_drafting_ends(tmp_path: Path, engine: Engine):
    served = _while_drafting(tmp_path, Models(DRAFTING), _cv)

    assert HEADLINE in served


def test_tailoring_and_drafting_overlapping_lose_neither_runs_data_and_the_plan_waits(
    tmp_path: Path, engine: Engine
):
    def waiting(_: TestClient, aid: int, read: "Future[Any]") -> bool:
        with pytest.raises(TimeoutError):  # the plan waits for the tailoring
            read.result(3)
        return get_application(engine, aid).fill_plan is None

    aid, (waited, served) = _overlapping(tmp_path, engine, Models(TAILORING), waiting)

    application = get_application(engine, aid)
    assert waited and application.fill_plan
    assert (application.state, application.cv_headline, application.cv_photo) == (
        "answers_checked",
        HEADLINE,
        "without",
    )
    assert (application.cv_error, application.draft_error) == (None, None)
    assert statuses(engine, CvChange, aid) == ["accepted"]
    assert statuses(engine, DraftAnswer, aid) == ["accepted"]
    assert HEADLINE in served  # the plan rendered the tailored CV


def test_a_failed_tailoring_is_shown_the_fill_goes_on_untailored_and_a_retry_click_runs_once(
    tmp_path: Path, engine: Engine
):
    backend = Models(tailoring=[FAILED, TAILORED])

    with chrome_client(tmp_path, backend) as client:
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
    assert statuses(engine, CvChange, aid) == ["accepted"]
    assert HEADLINE in retried


class _Endable(Models):
    """The models, a held agent's run over once it is told to end."""

    def stop(self, spec: AgentSpec) -> None:
        if spec.name in self.free:
            self.free[spec.name].set()


@pytest.mark.parametrize("state", ["answers_checked", "filled"])
def test_a_click_after_a_takeover_tailors_again_the_cv_it_ended_before_the_fill(
    tmp_path: Path, engine: Engine, state: str
):
    """Before the first fill, or while the form, filled, is asked to fill again: its tab may be
    half filled, so it is back to drafted."""
    backend = _Endable(TAILORING, tailoring=[TAILORED, TAILORED])
    with chrome_client(tmp_path, backend) as client, ThreadPoolExecutor(2) as pool:
        click = pool.submit(start_code_fill, client)
        try:
            assert backend.reached[TAILORING].wait(10)
            with Session(engine) as session:
                aid = session.scalars(select(Application.id)).one()
            read = pool.submit(post_form, client, aid)
            _until(lambda: get_application(engine, aid).state == "answers_checked")
            if state == "filled":
                with Session(engine) as session, session.begin():
                    app = session.get_one(Application, aid)
                    move(session, app, ApplicationState.FILLED, Actor.FILLING)
                    app.fill_plan, app.filled_fields, app.fill_count = [], [], 1
                    app.fill_again_at = NOON.replace(tzinfo=None)
            tab, url = {"tab_id": TAB}, f"/api/browser/copilot/{aid}/take-over"
            assert client.post(url, json=tab, headers=EXTENSION).status_code == 204
        finally:
            backend.free[TAILORING].set()
        assert (click.result(30), read.result(30).status_code) == (aid, 200)
        ended = get_application(engine, aid)
        closed = client.post(f"/api/browser/locks/{aid}/failure", json=tab, headers=EXTENSION)
        assert (closed.status_code, start_code_fill(client)) == (204, aid)
        served = _cv(client, aid)

    kept = "drafted" if state == "filled" else state
    assert (ended.state, ended.cv_error, ended.cv_photo) == (kept, None, None)
    assert backend.names.count(TAILORING) == 2
    application = get_application(engine, aid)
    assert (application.cv_error, application.cv_headline) == (None, HEADLINE)
    assert HEADLINE in served


def test_a_source_cv_that_fails_its_checks_reaches_the_extension_panel_in_words(
    tmp_path: Path, engine: Engine
):
    source = tmp_path / "cv" / "cv_fr.yaml"
    bullet = "Animation d'un atelier mensuel de revue de données avec les équipes métier."
    source.write_text(source.read_text().replace(bullet, "Ateliers \N{EM DASH} métier."))
    sentence = "The CV cv_fr.yaml fails its checks: 1 em or en dash found (U+2014, U+2013)"

    with chrome_client(tmp_path, Models()) as client:
        aid = start_code_fill(client)
        post_form(client, aid)
        status = client.get("/api/browser/copilot", params={"url": URL}, headers=EXTENSION)
        refused = client.post(f"/api/applications/{aid}/cv/headline", json={"text": "Data lead"})

    assert status.json()["cv_error"] == sentence
    assert refused.json()["detail"] == "refused_retry"  # its sentence is in the log
    assert get_application(engine, aid).fill_error == "cv_checks_failed:cv_fr.yaml: cv_dashes:1"


def test_a_retry_click_tailoring_the_cv_again_keeps_the_intro_the_candidate_typed(
    tmp_path: Path, engine: Engine
):
    mine = "Ingénieure data, je bâtis des pipelines sûrs pour la logistique."
    backend = Models(tailoring=[FAILED, TAILORED])

    with chrome_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        post_form(client, aid)  # the tailoring failed: the fill goes on untailored
        edited = client.post(f"/api/applications/{aid}/cv/intro", json={"text": mine})
        assert start_code_fill(client) == aid  # the retry
        retried = _cv(client, aid)

    assert edited.status_code == 200, edited.text
    application = get_application(engine, aid)
    assert (application.cv_error, application.cv_headline) == (None, HEADLINE)
    assert sorted(statuses(engine, CvChange, aid)) == ["accepted", "edited"]
    assert mine in retried and HEADLINE in retried


def test_a_retry_click_tailoring_the_cv_again_clears_the_warning_of_a_change_left_out(
    tmp_path: Path, engine: Engine
):
    source = tmp_path / "cv" / "cv_fr.yaml"

    with chrome_client(tmp_path, Models(tailoring=[FAILED, TAILORED])) as client:
        aid = start_code_fill(client)
        post_form(client, aid)  # the tailoring failed: the fill goes on untailored
        client.post(f"/api/applications/{aid}/cv/intro", json={"text": "Data engineer à Lyon."})
        was = source.read_text()
        source.write_text(was.replace("data depuis six ans", "data depuis sept ans"))
        client.post(f"/api/applications/{aid}/cv/headline", json={"text": "Data lead"})
        left_out = get_application(engine, aid).cv_warning
        files = client.get("/api/browser/copilot", params={"url": URL}, headers=EXTENSION)
        assert start_code_fill(client) == aid  # the retry

    assert left_out == "cv_change_left_out"
    assert [f["warning"] for f in files.json()["files"] if f["slot"] == "cv"] == [None]
    assert get_application(engine, aid).cv_warning is None


def test_a_click_retrying_drafting_and_tailoring_tailors_first_and_drafting_plans_after_it(
    tmp_path: Path, engine: Engine
):
    backend = Models(tailoring=[FAILED, TAILORED])
    backend.results[DRAFTING].appendleft(AgentError(DRAFTING, FailureKind.OVERLOADED))

    with chrome_client(tmp_path, backend) as client:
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
    backend = Models(TAILORING)

    with chrome_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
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

    backend = Models(TAILORING)
    aid, (reopened, served) = _overlapping(tmp_path, engine, backend, reopen)

    assert reopened == 409
    assert backend.names.count(TAILORING) == 1
    assert (get_application(engine, aid).state, HEADLINE in served) == ("answers_checked", True)


def test_a_reopen_after_a_failed_tailoring_tailors_again_and_clears_its_error(
    tmp_path: Path, engine: Engine
):
    backend = Models(tailoring=[FAILED, TAILORED])

    with chrome_client(tmp_path, backend) as client:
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
    backend = Models()

    with chrome_client(tmp_path, backend) as client:
        aid = start_code_fill(client)

    assert backend.names == [TAILORING]
    assert get_application(engine, aid).cv_headline == HEADLINE
    assert statuses(engine, CvChange, aid) == ["accepted"]


def test_outside_copilot_drafting_still_tailors_the_cv(tmp_path: Path, engine: Engine):
    unset = ("copilot_at", "copilot_tab_id", "copilot_language", "copilot_photo")
    aid = copilot_application(engine, **dict.fromkeys(unset))
    backend = FakeBackend([DRAFTED, SUPPORTED, TAILORED])

    draft_application(AgentRunner(backend), engine, aid, load_profile(tmp_path), tmp_path)

    assert [spec.name for spec in backend.specs] == [DRAFTING, JUDGE, TAILORING]
    assert (get_application(engine, aid).state, get_application(engine, aid).cv_headline) == (
        "drafted",
        HEADLINE,
    )
    assert statuses(engine, CvChange, aid) == ["pending"]


def test_a_restart_during_the_early_tailoring_keeps_its_cv_error_beside_the_stage_error(
    tmp_path: Path, engine: Engine
):
    def restart(_: TestClient, aid: int, __: "Future[Any]") -> Application:
        interrupt_runs(engine)
        return get_application(engine, aid)

    backend = Models(TAILORING)
    _, (stopped, _) = _overlapping(tmp_path, engine, backend, restart)

    assert (stopped.state, stopped.cv_error) == ("answers_checked", "interrupted_tailoring")
    assert stopped.fill_error == "interrupted_filling"


def test_a_restart_during_draftings_tailoring_outside_copilot_leaves_no_cv_error(
    tmp_path: Path, engine: Engine
):
    unset = ("copilot_at", "copilot_tab_id", "copilot_language", "copilot_photo")
    aid = copilot_application(engine, **dict.fromkeys(unset))
    backend = Models(TAILORING)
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
    assert agent_runs(engine, aid)[TAILORING].outcome != RUNNING
