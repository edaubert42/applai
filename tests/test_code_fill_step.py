"""Code fill follows the form's URL step (#1090): on copilot, an offer page whose form is one step
away (another page, or a step of the same page) is followed once by navigating the locked tab, and
the form there is read and filled by code, with no agent. In the real app on a real database; the
models are mocked."""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_code_fill import (  # type: ignore[import-not-found]
    ALL_HELD,
    FILLED,
    FORM,
    IDENTITY,
    NO_FORM,
    NOON,
    PAGE,
    PLANNED,
    TAB,
    URL,
    _agents,  # pyright: ignore[reportPrivateUsage]
    _drafted,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _moves,  # pyright: ignore[reportPrivateUsage]
    _overlapping,  # pyright: ignore[reportPrivateUsage]
    _post,  # pyright: ignore[reportPrivateUsage]
    _report,  # pyright: ignore[reportPrivateUsage]
)
from test_code_fill import engine as engine  # type: ignore[import-not-found]  # fixture
from test_form_reader import EXTENSION, Chrome, _app, _read  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

from applai.models import Application

BOARD = "https://jobs.example.org/offres/northwind-42"  # a board's offer: its form is on Lever
STEP = "https://jobs.lever.co/northwind/9d3f-data-engineer/apply"
BOARD_PAGE = f'<h1>Data engineer</h1><a href="{STEP}">Postuler</a>'
APPLY = f"{URL}/apply"  # the « Postuler » of Northwind's Lever page
OFF_HOSTS = "https://careers.example.org/northwind/apply"


def _client(tmp_path: Path, backend: Chrome) -> TestClient:
    app = _app(tmp_path, backend, clock=lambda: NOON, pages={BOARD: BOARD_PAGE})
    return TestClient(app, base_url="http://127.0.0.1")


def _start(client: TestClient, url: str = URL) -> int:
    body = {"url": url, "html": PAGE, "tab_id": TAB, "language": "fr", "photo": "auto"}
    started = client.post(
        "/api/browser/copilot", json=body | {"code_fill": True}, headers=EXTENSION
    )
    assert started.status_code == 202, started.text
    return started.json()["application_id"]


def _follow(url: str) -> dict[str, Any]:
    return {"answer": "follow", "actions": [], "url": url}


AGENT: dict[str, Any] = {"answer": "agent", "actions": []}


def test_a_board_s_form_is_waited_for_followed_once_and_filled_whole_by_code_with_no_agent(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*_drafted())  # Review finds no result: it fails, after its one start

    with _client(tmp_path, backend) as client:
        aid = _start(client, BOARD)  # its Google Jobs search waits for the extension
        waiting = _post(client, aid, NO_FORM, url=BOARD)
        path = f"/api/browser/apply-links/{aid}/failure"  # no search: its page's link is the form
        searched = client.post(path, json={}, headers=EXTENSION)
        followed = _post(client, aid, NO_FORM, url=BOARD)
        stepped = _get(engine, aid)
        filled = _post(client, aid, PLANNED, url=STEP)
        report = _report(client, aid, ALL_HELD)

    assert waiting.json() == {"answer": "wait", "actions": []}  # never agent before the step ends
    assert searched.status_code == 204
    assert followed.json() == _follow(STEP)
    assert (stepped.copilot_step_at, stepped.lock_tab) == (NOON.replace(tzinfo=None), TAB)
    assert (stepped.state, stepped.form_fields) == ("created", None)
    assert _fills(filled) == IDENTITY
    assert report.status_code == 204
    assert _moves(engine, aid).count(FILLED) == 1
    assert _get(engine, aid).form_url == STEP
    assert _agents(backend) == ["drafting", "drafting_judge", "review"]  # no reader, no filler


@pytest.mark.parametrize(
    ("href", "answer", "agents"),
    [(APPLY, _follow(APPLY), []), (OFF_HOSTS, AGENT, ["form_reader"])],
)
def test_a_read_s_postuler_on_its_allowed_hosts_is_followed_and_one_off_them_is_answered_agent(
    tmp_path: Path, engine: Engine, href: str, answer: dict[str, Any], agents: list[str]
):
    backend = Chrome(_read(error="chrome_not_connected"))

    with _client(tmp_path, backend) as client:
        aid = _start(client)  # its form's URL is the Lever page itself
        posted = _post(client, aid, NO_FORM, apply_href=href)

    application = _get(engine, aid)
    assert posted.json() == answer
    assert _agents(backend) == agents
    assert (application.copilot_step_at is None) == bool(agents)
    assert (application.state, application.form_fields) == ("created", None)


@pytest.mark.parametrize(
    ("after", "answer", "agents"),
    [(FORM, "fill", ["drafting"]), (NO_FORM, "agent", ["form_reader"])],
)
def test_a_hash_step_is_followed_once_then_its_form_is_filled_or_the_form_reader_reads_the_tab(
    tmp_path: Path, engine: Engine, after: list[dict[str, Any]], answer: str, agents: list[str]
):
    backend = Chrome(_read(error="chrome_not_connected"))
    step = f"{URL}#declareStep1"

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        with (
            Session(engine) as session,
            session.begin(),
        ):  # its « Postuler » opens a step of the page
            session.get_one(Application, aid).form_url = step
        followed = _post(client, aid, NO_FORM)
        read = _post(client, aid, after, url=step)

    assert followed.json() == _follow(step)
    assert read.json()["answer"] == answer
    if answer == "fill":
        assert _fills(read) == IDENTITY
    assert _agents(backend) == agents


@pytest.mark.parametrize("again", ["retry", "click"])
def test_follow_is_answered_once_a_read_again_or_after_a_new_click_is_answered_agent(
    tmp_path: Path, engine: Engine, again: str
):
    backend = Chrome(_read(error="chrome_not_connected"))

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        followed = _post(client, aid, NO_FORM, apply_href=APPLY)
        if again == "click":  # the candidate clicks « Remplir avec applAI » again: kept on purpose
            assert _start(client) == aid
        retried = _post(client, aid, NO_FORM, apply_href=APPLY)  # a worker restarted reads again

    assert (followed.json(), retried.json()) == (_follow(APPLY), AGENT)
    assert _agents(backend) == ["form_reader"]
    assert _get(engine, aid).form_agent_error == "form_agent_chrome"  # shown as today


def test_two_overlapping_reads_follow_the_step_once_and_the_other_is_answered_agent(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(_read(error="chrome_not_connected"))

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        read = lambda: _post(client, aid, NO_FORM, apply_href=APPLY)  # noqa: E731
        both = _overlapping(client, read, read)

    assert sorted(answer.json()["answer"] for answer in both) == ["agent", "follow"]
    assert _agents(backend) == ["form_reader"]
    assert _get(engine, aid).copilot_step_at == NOON.replace(tzinfo=None)


def test_a_url_step_a_restart_lost_is_looked_up_again_so_the_tab_never_waits_forever(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(_read(error="chrome_not_connected"))

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        with Session(engine) as session, session.begin():  # the start's find_form, lost
            app = session.get_one(Application, aid)
            app.form_url, app.form_url_error = None, None
        waiting = _post(client, aid, NO_FORM, apply_href=APPLY)
        found = _get(engine, aid).form_url
        again = _post(client, aid, NO_FORM, apply_href=APPLY)

    assert waiting.json()["answer"] == "wait"
    assert found == URL  # looked up again: the next read follows or goes to the form_reader
    assert again.json()["answer"] in ("follow", "agent")
