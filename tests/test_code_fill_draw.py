"""Code fill waits for Workday to draw its fields (#1124): on copilot, a read of a Workday apply
page with no field and no sign-in control is answered wait for up to 20 s after the click, or after
the URL step was followed, and only then goes to the form_reader. In the real app on a real
database, a clock the test moves; the models are mocked."""

import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_code_fill import (  # type: ignore[import-not-found]
    EXTENSION,
    FORM,
    IDENTITY,
    NO_FORM,
    NOON,
    TAB,
    Chrome,
    _agents,  # pyright: ignore[reportPrivateUsage]
    _field,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _overlapping,  # pyright: ignore[reportPrivateUsage]
)
from test_code_fill import (
    engine as engine,  # fixture
)
from test_code_fill_pages import (  # type: ignore[import-not-found]
    APPLY,
    JOB,
    _start_workday,  # pyright: ignore[reportPrivateUsage]
)
from test_form_reader import _app, _read  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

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
    return TestClient(_app(tmp_path, backend, clock=clock), base_url="http://127.0.0.1")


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


def test_a_workday_apply_page_with_no_field_is_waited_for_20_s_then_goes_to_the_form_reader(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(_read(error="chrome_not_connected")), Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = _start_workday(client)
        first = _read_at(client, aid, [])
        waited = _agents(backend)
        clock.after(21)
        later = _read_at(client, aid, [])

    assert (first.json(), waited) == (WAIT, [])  # no form_reader yet
    assert later.json() == AGENT
    assert _agents(backend) == ["form_reader"]
    assert (_get(engine, aid).state, _get(engine, aid).form_fields) == ("created", None)


def test_a_form_drawn_after_the_wait_is_read_by_code_and_the_form_reader_never_runs(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(), Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = _start_workday(client)
        waited = _read_at(client, aid, [])
        clock.after(6)  # Workday draws its fields
        drawn = _read_at(client, aid, FORM)

    application = _get(engine, aid)
    assert waited.json() == WAIT
    assert _fills(drawn) == IDENTITY
    assert application.code_fill_reports == {}  # code read the form
    assert application.state == "form_captured"
    assert "form_reader" not in _agents(backend)


def test_a_read_with_no_field_off_workday_is_followed_then_answered_agent_with_no_wait(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(_read(error="chrome_not_connected")), Clock()
    step = f"{LEVER}/apply"

    with _client(tmp_path, backend, clock) as client:
        aid = _start_workday(client)
        _set(engine, aid, form_url=step)
        followed = _read_at(client, aid, NO_FORM, url=LEVER)
        again = _read_at(client, aid, NO_FORM, url=step)

    assert followed.json() == {"answer": "follow", "actions": [], "url": step}
    assert again.json() == AGENT  # off Workday, its apply page is no one to wait for
    assert _agents(backend) == ["form_reader"]


@pytest.mark.parametrize(
    ("read", "answer"), [({"google_sign_in": True}, "google"), ({"fields": "password"}, "sign_in")]
)
def test_a_workday_sign_in_read_is_still_answered_google_or_sign_in(
    tmp_path: Path, engine: Engine, read: dict[str, Any], answer: str
):
    backend, clock = Chrome(), Clock()
    fields = [_field("Mot de passe", "password")] if read.get("fields") else []

    with _client(tmp_path, backend, clock) as client:
        aid = _start_workday(client)
        posted = _read_at(client, aid, fields, google_sign_in=bool(read.get("google_sign_in")))

    assert posted.json()["answer"] == answer
    assert _agents(backend) == []


def test_the_wait_after_a_followed_step_counts_from_the_step_not_from_the_click(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(_read(error="chrome_not_connected")), Clock()
    clock.after(60)  # long after the click: only the step's 20 s count

    with _client(tmp_path, backend, clock) as client:
        aid = _start_workday(client)
        _set(engine, aid, copilot_at=NOON.replace(tzinfo=None), form_url=APPLY)
        followed = _read_at(client, aid, [], url=JOB)  # the offer's page: the form is one step on
        within = _read_at(client, aid, [])
        clock.after(60 + 21)
        past = _read_at(client, aid, [])

    assert followed.json() == {"answer": "follow", "actions": [], "url": APPLY}
    assert (within.json(), past.json()) == (WAIT, AGENT)
    assert _agents(backend) == ["form_reader"]


def test_a_read_again_after_the_extension_restarts_is_waited_for_until_the_20_s_are_over(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(_read(error="chrome_not_connected")), Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = _start_workday(client)
        answers: list[dict[str, Any]] = []
        for seconds in (0, 10, 19, 21):  # the minute alarm reads again, whatever it read before
            clock.after(seconds)
            answers.append(_read_at(client, aid, []).json())

    assert answers == [WAIT, WAIT, WAIT, AGENT]
    assert _agents(backend) == ["form_reader"]
    assert _get(engine, aid).copilot_step_at is None  # a wait keeps no state


def test_two_overlapping_reads_with_no_field_are_both_answered_wait_and_start_no_agent(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(), Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = _start_workday(client)
        answers = _overlapping(
            client, lambda: _read_at(client, aid, []), lambda: _read_at(client, aid, [])
        )

    assert [answer.json() for answer in answers] == [WAIT, WAIT]
    assert _agents(backend) == []
    assert _get(engine, aid).state == "created"


def test_a_form_reader_already_running_is_answered_agent_and_no_second_one_starts(
    tmp_path: Path, engine: Engine
):
    release, running = threading.Event(), threading.Event()

    def hold(_: Path) -> None:
        running.set()
        release.wait(10)

    backend = Chrome(_read(error="chrome_not_connected"), during=hold)
    clock = Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = _start_workday(client)
        clock.after(21)
        _read_at(client, aid, [])  # past the wait: the form_reader starts
        assert running.wait(10)
        clock.after(22)
        busy = _read_at(client, aid, [])  # reading: not a wait, not a second reader
        release.set()

    assert busy.json() == AGENT
    assert _agents(backend) == ["form_reader"]


def test_an_application_taken_over_by_hand_is_refused_409_with_no_wait(
    tmp_path: Path, engine: Engine
):
    backend, clock = Chrome(), Clock()

    with _client(tmp_path, backend, clock) as client:
        aid = _start_workday(client)
        _set(engine, aid, by_hand_at=NOON.replace(tzinfo=None))
        answer = _read_at(client, aid, [])

    assert answer.status_code == 409
    assert _agents(backend) == []
