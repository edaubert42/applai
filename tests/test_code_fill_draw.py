"""Code fill waits for a page to draw its fields (#1124, Workday; #1370, any site): on copilot, a
read of a page with no field and no sign-in control is answered wait for up to 20 s after the
click, or after the URL step was followed, and only then goes to the form_reader. In the real app
on a real database, a clock the test moves; the models are mocked."""

import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from chrome_reading import EXTENSION, Chrome, chrome_app, form_read, get_application
from code_filling import (
    FORM,
    IDENTITY,
    NO_FORM,
    NOON,
    TAB,
    agent_names,
    fill_actions,
    overlapping_calls,
    post_form,
    read_field,
    start_code_fill,
)
from code_filling import engine as engine  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from workday_pages import APPLY, JOB, start_workday

from applai.models import Application

WAIT: dict[str, Any] = {"answer": "wait", "actions": []}
AGENT: dict[str, Any] = {"answer": "agent", "actions": []}
LEVER = "https://jobs.lever.co/northwind/7c1e-data-engineer"


class Clock:
    """The server's clock, which a test moves."""

    def __init__(self) -> None:
        self.now = NOON

    def __call__(self) -> datetime:
        return self.now

    def after(self, seconds: int) -> None:
        self.now = NOON + timedelta(seconds=seconds)


def _client(tmp_path: Path, backend: Chrome, clock: Clock) -> TestClient:
    return TestClient(chrome_app(tmp_path, backend, clock=clock), base_url="http://127.0.0.1")


def _read_at(
    client: TestClient, aid: int, fields: list[dict[str, Any]], url: str = APPLY, **read: Any
) -> Any:
    body = {"tab_id": TAB, "url": url, "fields": fields, "send": False, "google_sign_in": False}
    return client.post(f"/api/browser/code-fills/{aid}", json=body | read, headers=EXTENSION)


def _set(engine: Engine, aid: int, **values: Any) -> None:
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, aid)
        for name, value in values.items():
            setattr(application, name, value)


def test_a_form_drawn_after_the_wait_is_read_by_code_and_the_form_reader_never_runs(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(), Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = start_workday(client)
        waited = _read_at(client, aid, [])
        clock.after(6)  # Workday draws its fields
        drawn = _read_at(client, aid, FORM)

    application = get_application(engine, aid)
    assert waited.json() == WAIT
    assert fill_actions(drawn) == IDENTITY
    assert application.code_fill_reports == {}  # code read the form
    assert application.state == "form_captured"
    assert "form_reader" not in agent_names(backend)


# The form's fields drawn before their labels: each is named by its control's type.
UNNAMED = [read_field(field["type"], field["type"]) for field in FORM]


def _locked(client: TestClient) -> list[tuple[int, int]]:
    locks = client.get("/api/browser/locks", headers=EXTENSION).json()
    return [(lock["application_id"], lock["tab_id"]) for lock in locks]


def test_a_form_read_with_no_names_yet_is_waited_for_then_captured_with_them(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(), Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = start_code_fill(client)
        waited = post_form(client, aid, UNNAMED, unnamed=True)
        early, locked = get_application(engine, aid), _locked(client)
        started = agent_names(backend)
        clock.after(2)
        named = post_form(client, aid, FORM)

    assert waited.json() == WAIT
    assert (early.state, early.form_fields, started) == ("created", None, [])
    assert locked == [(aid, TAB)]
    assert fill_actions(named) == IDENTITY
    labels = [field["label"] for field in get_application(engine, aid).form_fields or []]
    assert labels == [field["label"] for field in FORM]


def test_a_form_that_never_gets_its_names_is_captured_20_s_after_the_click(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(), Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = start_code_fill(client)
        answers: list[str] = []
        for seconds in (0, 10, 19, 21):  # read again by the loop, or after the extension restarts
            clock.after(seconds)
            answers.append(post_form(client, aid, UNNAMED, unnamed=True).json()["answer"])

    assert answers == ["wait", "wait", "wait", "fill"]
    assert get_application(engine, aid).state == "form_captured"
    assert "form_reader" not in agent_names(backend)


def test_two_overlapping_reads_with_no_names_are_both_answered_wait_and_capture_nothing(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()

    with _client(tmp_path, backend, Clock()) as client:
        aid = start_code_fill(client)
        read = lambda: post_form(client, aid, UNNAMED, unnamed=True)  # noqa: E731
        answers = overlapping_calls(client, read, read)

    assert [answer.json() for answer in answers] == [WAIT, WAIT]
    assert agent_names(backend) == []
    application = get_application(engine, aid)
    assert (application.state, application.form_fields) == ("created", None)


def test_a_post_that_says_nothing_about_names_is_captured_at_once(tmp_path: Path, engine: Engine):
    with _client(tmp_path, Chrome(), Clock()) as client:
        aid = start_code_fill(client)
        posted = post_form(client, aid, UNNAMED)  # an older extension's

    assert posted.json()["answer"] == "fill"
    assert get_application(engine, aid).state == "form_captured"


def test_a_form_with_no_names_off_the_locks_hosts_is_captured_not_waited_for(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, Chrome(), Clock()) as client:
        aid = start_code_fill(client)
        # off its lock's hosts, the loop never reads the tab again: a wait would not end
        posted = post_form(
            client, aid, UNNAMED, url="https://careers.northwind.example/apply", unnamed=True
        )

    assert posted.json()["answer"] == "fill"
    assert get_application(engine, aid).state == "form_captured"


def test_a_page_with_no_form_and_no_names_yet_waits_before_the_form_reader(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(form_read(error="chrome_not_connected")), Clock()
    fields = [read_field("text", "text")]  # its file field not drawn yet

    with _client(tmp_path, backend, clock) as client:
        aid = start_workday(client)
        _set(engine, aid, form_url=LEVER)
        answers: list[dict[str, Any]] = []
        for seconds in (0, 21):
            clock.after(seconds)
            answers.append(_read_at(client, aid, fields, url=LEVER, unnamed=True).json())

    assert answers == [WAIT, AGENT]
    assert agent_names(backend) == ["form_reader"]


def test_a_form_drawn_seconds_after_the_step_off_workday_is_read_by_code(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(), Clock()
    step = f"{LEVER}/apply"

    with _client(tmp_path, backend, clock) as client:
        aid = start_workday(client)
        _set(engine, aid, form_url=step)
        followed = _read_at(client, aid, NO_FORM, url=LEVER)
        clock.after(3)
        waited = _read_at(client, aid, [], url=step)  # loaded, its fields not drawn yet
        clock.after(5)
        drawn = _read_at(client, aid, FORM, url=step)

    assert followed.json()["answer"] == "follow"
    assert waited.json() == WAIT
    assert fill_actions(drawn) == IDENTITY
    assert get_application(engine, aid).state == "form_captured"
    assert "form_reader" not in agent_names(backend)


def test_a_page_off_workday_that_never_draws_a_field_goes_to_the_form_reader_after_20_s(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(form_read(error="chrome_not_connected")), Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = start_workday(client)
        _set(engine, aid, form_url=LEVER)
        answers: list[dict[str, Any]] = []
        for seconds in (0, 19, 21):  # opened on the form itself: no step to follow
            clock.after(seconds)
            answers.append(_read_at(client, aid, [], url=LEVER).json())

    assert answers == [WAIT, WAIT, AGENT]
    assert agent_names(backend) == ["form_reader"]


def test_a_tab_waited_for_with_no_step_is_locked_so_its_loop_can_fill_it_and_start_again(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(), Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = start_workday(client)
        _set(engine, aid, form_url=LEVER)
        waited = _read_at(client, aid, [], url=LEVER)
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()
        clock.after(5)
        drawn = _read_at(client, aid, FORM, url=LEVER)

    assert waited.json() == WAIT
    assert [(lock["application_id"], lock["tab_id"], lock["copilot"]) for lock in locks] == [
        (aid, TAB, True)
    ]
    assert fill_actions(drawn) == IDENTITY


def test_a_page_with_no_field_off_the_locks_hosts_goes_to_the_form_reader_with_no_wait_nor_lock(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(form_read(error="chrome_not_connected")), Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = start_workday(client)
        _set(engine, aid, form_url=LEVER, copilot_step_at=NOON.replace(tzinfo=None))
        moved = _read_at(client, aid, [], url="https://careers.northwind.example/apply")
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()

    assert (moved.json(), locks) == (AGENT, [])
    assert agent_names(backend) == ["form_reader"]


def test_a_page_with_fields_but_no_form_is_followed_then_answered_agent_with_no_wait(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(form_read(error="chrome_not_connected")), Clock()
    step = f"{LEVER}/apply"

    with _client(tmp_path, backend, clock) as client:
        aid = start_workday(client)
        _set(engine, aid, form_url=step)
        followed = _read_at(client, aid, NO_FORM, url=LEVER)
        again = _read_at(client, aid, NO_FORM, url=step)

    assert followed.json() == {"answer": "follow", "actions": [], "url": step}
    assert again.json() == AGENT  # drawn, and it holds no form: nothing to wait for
    assert agent_names(backend) == ["form_reader"]


@pytest.mark.parametrize(
    ("read", "answer"), [({"google_sign_in": True}, "google"), ({"fields": "password"}, "sign_in")]
)
def test_a_workday_sign_in_read_is_still_answered_google_or_sign_in(
    tmp_path: Path, engine: Engine, read: dict[str, Any], answer: str
):
    backend, clock = Chrome(), Clock()
    fields = [read_field("Mot de passe", "password")] if read.get("fields") else []

    with _client(tmp_path, backend, clock) as client:
        aid = start_workday(client)
        posted = _read_at(client, aid, fields, google_sign_in=bool(read.get("google_sign_in")))

    assert posted.json()["answer"] == answer
    assert agent_names(backend) == []


def test_the_wait_after_a_followed_step_counts_from_the_step_not_from_the_click(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(form_read(error="chrome_not_connected")), Clock()
    clock.after(60)  # long after the click: only the step's 20 s count

    with _client(tmp_path, backend, clock) as client:
        aid = start_workday(client)
        _set(engine, aid, copilot_at=NOON.replace(tzinfo=None), form_url=APPLY)
        followed = _read_at(client, aid, [], url=JOB)  # the offer's page: the form is one step on
        within = _read_at(client, aid, [])
        clock.after(60 + 21)
        past = _read_at(client, aid, [])

    assert followed.json() == {"answer": "follow", "actions": [], "url": APPLY}
    assert (within.json(), past.json()) == (WAIT, AGENT)
    assert agent_names(backend) == ["form_reader"]


def test_a_read_again_after_the_extension_restarts_is_waited_for_until_the_20_s_are_over(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(form_read(error="chrome_not_connected")), Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = start_workday(client)
        answers: list[dict[str, Any]] = []
        for seconds in (0, 10, 19, 21):  # the minute alarm reads again, whatever it read before
            clock.after(seconds)
            answers.append(_read_at(client, aid, []).json())

    assert answers == [WAIT, WAIT, WAIT, AGENT]
    assert agent_names(backend) == ["form_reader"]
    application = get_application(engine, aid)
    assert (application.state, application.form_fields) == ("created", None)
    assert application.copilot_step_at is None  # a wait keeps no state


def test_two_overlapping_reads_with_no_field_are_both_answered_wait_and_start_no_agent(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(), Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = start_workday(client)
        answers = overlapping_calls(
            client, lambda: _read_at(client, aid, []), lambda: _read_at(client, aid, [])
        )

    assert [answer.json() for answer in answers] == [WAIT, WAIT]
    assert agent_names(backend) == []
    assert get_application(engine, aid).state == "created"


def test_a_form_reader_already_running_is_answered_agent_and_no_second_one_starts(
    tmp_path: Path, engine: Engine
):
    release, running = threading.Event(), threading.Event()

    def hold(_: Path) -> None:
        running.set()
        release.wait(10)

    backend = Chrome(form_read(error="chrome_not_connected"), during=hold)
    clock = Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = start_workday(client)
        clock.after(21)
        _read_at(client, aid, [])  # past the wait: the form_reader starts
        assert running.wait(10)
        clock.after(22)
        busy = _read_at(client, aid, [])  # reading: not a wait, not a second reader
        release.set()

    assert busy.json() == AGENT
    assert agent_names(backend) == ["form_reader"]
