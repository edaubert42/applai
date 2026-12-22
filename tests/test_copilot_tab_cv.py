"""An offer accepted with « Intéressé » gets a tailored CV when its tab is posted, as an offer
started with the extension's button does (#1131). In the real app on a real database; the models
are mocked.

Paths covered: the tab's first post, a second post (409), a failed tailoring then the button's
retry, the button's click after a tailoring that ended, and while it runs."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from chrome_reading import get_application
from code_filling import post_form, start_code_fill
from copilot_tab_asks import accept_offer, post_tab
from early_cv_runs import (
    DRAFTING,
    FAILED,
    HEADLINE,
    TAILORING,
    Models,
    agent_runs,
    chrome_client,
    statuses,
)
from early_cv_runs import engine as engine  # fixture
from sqlalchemy import Engine

from applai.models import CvChange


def test_a_tab_posted_for_an_interested_offer_tailors_its_cv_before_drafting(
    tmp_path: Path, engine: Engine
):
    backend = Models()

    with chrome_client(tmp_path, backend) as client:
        aid = accept_offer(client, engine)
        tab = post_tab(client, aid)
        assert tab.status_code == 202, tab.text
        after_tab = get_application(engine, aid)
        post_form(client, aid)  # the extension's first read: Drafting

    runs = agent_runs(engine, aid)
    assert (after_tab.state, after_tab.cv_headline, after_tab.cv_error) == (
        "created",
        HEADLINE,
        None,
    )
    assert runs[TAILORING].started_at <= runs[DRAFTING].started_at
    assert statuses(engine, CvChange, aid) == ["accepted"]


def test_a_second_post_on_the_same_tab_starts_no_second_tailoring(tmp_path: Path, engine: Engine):
    backend = Models()

    with chrome_client(tmp_path, backend) as client:
        aid = accept_offer(client, engine)
        first, second = post_tab(client, aid), post_tab(client, aid)

    assert (first.status_code, second.status_code) == (202, 409)
    assert backend.names == [TAILORING]


def test_a_failed_tailoring_keeps_its_error_and_the_buttons_click_retries_it_once(
    tmp_path: Path, engine: Engine
):
    backend = Models(tailoring=[FAILED, Models().results[TAILORING][0]])

    with chrome_client(tmp_path, backend) as client:
        aid = accept_offer(client, engine)
        tab = post_tab(client, aid)
        failed = get_application(engine, aid)
        assert start_code_fill(client) == aid  # the retry
        start_code_fill(client)  # a second click: nothing to retry

    application = get_application(engine, aid)
    assert tab.status_code == 202  # the tab is opened: the fill goes on untailored
    assert (failed.state, failed.cv_error, failed.cv_photo) == ("created", str(FAILED), None)
    assert (application.cv_error, application.cv_headline) == (None, HEADLINE)
    assert backend.names.count(TAILORING) == 2


def test_the_buttons_click_after_the_tab_tailors_exactly_once(tmp_path: Path, engine: Engine):
    backend = Models()

    with chrome_client(tmp_path, backend) as client:
        aid = accept_offer(client, engine)
        post_tab(client, aid)
        assert start_code_fill(client) == aid

    assert backend.names == [TAILORING]


def test_the_buttons_click_while_the_tabs_tailoring_runs_starts_no_second_run(
    tmp_path: Path, engine: Engine
):
    backend = Models(TAILORING)

    with chrome_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = accept_offer(client, engine)
        tab = pool.submit(post_tab, client, aid)
        try:
            assert backend.reached[TAILORING].wait(10)
            clicked = start_code_fill(client)
        finally:
            backend.free[TAILORING].set()
        assert tab.result(30).status_code == 202

    assert clicked == aid
    assert backend.names == [TAILORING]
    assert get_application(engine, aid).cv_headline == HEADLINE


def test_the_draft_says_the_tabs_tailoring_runs(tmp_path: Path, engine: Engine):
    backend = Models(TAILORING)

    with chrome_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = accept_offer(client, engine)
        tab = pool.submit(post_tab, client, aid)
        try:
            assert backend.reached[TAILORING].wait(10)
            during = client.get(f"/api/applications/{aid}/draft").json()["cv_tailoring"]
        finally:
            backend.free[TAILORING].set()
        tab.result(30)
        after = client.get(f"/api/applications/{aid}/draft").json()["cv_tailoring"]

    assert (during, after) == (True, False)


def test_a_watchless_app_refuses_the_tab_and_starts_nothing(tmp_path: Path, engine: Engine):
    backend = Models()

    with chrome_client(tmp_path, backend) as client:
        aid = accept_offer(client, engine)
        client.app.state.watch = None  # type: ignore[attr-defined]
        tab = post_tab(client, aid)

    assert tab.status_code == 503
    assert get_application(engine, aid).copilot_at is None
    assert backend.names == []
