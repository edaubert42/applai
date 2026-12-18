"""« Intéressé » asks the extension for a tab where copilot fills the offer's form (#1045). In the
real app on a real database, its real migrations; the models are mocked."""

import json
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from helpers import alembic_config
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_code_fill import (  # type: ignore[import-not-found]
    FORM,
    NO_FORM,
    NOON,
    OTHER_TAB,
    TAB,
    URL,
    _agents,  # pyright: ignore[reportPrivateUsage]
    _client,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _overlapping,  # pyright: ignore[reportPrivateUsage]
    _post,  # pyright: ignore[reportPrivateUsage]
)
from test_filling_cv import _sources  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_form_reader import EXTENSION, LINKEDIN, Chrome, _read  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

from applai.agents import FakeBackend
from applai.app import create_app
from applai.models import Application, Offer
from applai.orchestrator import Actor, move

FRENCH = "<p>Northwind relie les entrepôts de ses clients et cherche un ingénieur données.</p>"
ENGLISH = "<p>Northwind links its customers' warehouses and is hiring a data engineer.</p>"
BOARD = "https://jobs.example.org/offres/northwind-42"  # its form is looked for on its page: a 404
PASTED = "https://jobs.lever.co/northwind/9d3f-data-engineer/apply"


@pytest.fixture
def engine(scanned_engine: Engine, tmp_path: Path) -> Engine:
    """The demo profile without CV sources: a CV in either language."""
    write_profile_without_cv_sources(tmp_path)
    return scanned_engine


def _offer(engine: Engine, url: str = URL, description: str = FRENCH) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url=url,
            title="Data engineer",
            company="Northwind",
            description=description,
            state="later",
        )
        session.add(offer)
        session.flush()
        return offer.id


def _accept(client: TestClient, engine: Engine, decision: str = "interested", **offer: Any) -> int:
    """The candidate accepts a fictional Northwind offer on the To review screen: its
    application's id."""
    offer_id = _offer(engine, **offer)
    decided = client.post(f"/api/offers/{offer_id}/decision", json={"decision": decision})
    assert decided.status_code == 201, decided.text
    with Session(engine) as session, session.begin():
        return session.query(Application.id).filter_by(offer_id=offer_id).one()[0]


def _asked(client: TestClient) -> list[tuple[int, str]]:
    listed = client.get("/api/browser/code-fills", headers=EXTENSION)
    assert listed.status_code == 200, listed.text
    return [(row["application_id"], row["url"]) for row in listed.json()]


def _tab(client: TestClient, aid: int, tab: int = TAB) -> Any:
    return client.post(
        f"/api/browser/code-fills/{aid}/tab", json={"tab_id": tab}, headers=EXTENSION
    )


def _copilot(engine: Engine, aid: int) -> tuple[Any, ...]:
    application = _get(engine, aid)
    return (
        application.copilot_at,
        application.copilot_tab_id,
        application.copilot_language,
        application.copilot_photo,
    )


def test_an_offer_accepted_with_interested_is_listed_with_its_form_and_fast_apply_is_not(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()  # no form_reader runs: the tab's first read decides

    with _client(tmp_path, backend) as client:
        interested = _accept(client, engine)
        fast = _accept(client, engine, "fast_apply", url=f"{URL}-2")
        linkedin = _accept(client, engine, url=LINKEDIN)  # Easy Apply: no link in its page
        page = client.post(
            f"/api/browser/apply-links/{linkedin}",
            headers=EXTENSION,
            json={"html": "<a href='/jobs'>Emplois</a>"},
        )
        listed = _asked(client)
    demo_app = create_app(tmp_path, frontend_dir=tmp_path / "none", demo=True)
    with TestClient(demo_app, base_url="http://127.0.0.1") as demo:
        in_demo = demo.get("/api/browser/code-fills", headers=EXTENSION).json()

    assert page.status_code == 204
    assert listed == [(interested, URL), (linkedin, LINKEDIN)]  # LinkedIn's: the offer's page
    assert fast not in [aid for aid, _ in listed]
    [reader] = backend.specs  # fast apply's form is read as before; the others wait for a tab
    assert json.loads(reader.input)["form_url"] == f"{URL}-2"
    assert _get(engine, interested).state == "created"
    assert in_demo == []


def test_an_offer_whose_language_has_no_cv_source_is_not_listed_and_its_form_reader_runs(
    tmp_path: Path, engine: Engine
):
    _sources(tmp_path, "fr")
    backend = Chrome(_read(error="chrome_not_connected"))

    with _client(tmp_path, backend) as client:
        aid = _accept(client, engine, description=ENGLISH)
        listed = _asked(client)

    assert listed == []
    assert _agents(backend) == ["form_reader"]  # as before this change
    assert _get(engine, aid).tab_asked_at is None


def test_an_application_accepted_before_this_change_is_never_listed(tmp_path: Path, engine: Engine):
    with Session(engine) as session, session.begin():
        session.add(Application(user_id=1, offer_id=_offer(engine), state="created", form_url=URL))
    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0065")  # the revision before this change

    with _client(tmp_path, Chrome()) as client:  # opening the app upgrades the database
        listed = _asked(client)

    assert listed == []


def test_its_tab_makes_it_a_copilot_application_no_longer_listed_read_first_by_the_extension(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(_read(error="chrome_not_connected"))

    with _client(tmp_path, backend) as client:
        aid = _accept(client, engine)
        posted = _tab(client, aid)
        listed, agents = _asked(client), _agents(backend)
        read = _post(client, aid, NO_FORM)  # the extension's first read: no form there

    assert (posted.status_code, posted.json()["application_id"]) == (202, aid)
    assert _copilot(engine, aid) == (NOON.replace(tzinfo=None), TAB, "fr", "auto")
    assert (listed, agents) == ([], [])
    assert read.json()["answer"] == "agent"
    assert _agents(backend) == ["form_reader"]  # once the extension read the tab, in that tab


def test_a_second_tab_is_refused_409_and_the_first_stays_and_of_two_at_once_one_wins(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, FakeBackend([])) as client:
        aid = _accept(client, engine)
        first, second = _tab(client, aid), _tab(client, aid, OTHER_TAB)
        other = _accept(client, engine, url=f"{URL}-2")
        both = _overlapping(client, lambda: _tab(client, other), lambda: _tab(client, other, 77))
        captured = _post(client, aid)  # the first tab's read is still the copilot tab's

    assert (first.status_code, second.status_code) == (202, 409)
    assert _get(engine, aid).copilot_tab_id == TAB
    assert _fills(captured)[0][1] == FORM[0]["label"]
    assert sorted(answer.status_code for answer in both) == [202, 409]
    [won] = [tab for tab, answer in zip((TAB, 77), both, strict=True) if answer.status_code == 202]
    assert _get(engine, other).copilot_tab_id == won


@pytest.mark.parametrize(("state", "status"), [("sent", 409), ("dropped", 409), (None, 404)])
def test_a_tab_for_an_application_sent_dropped_or_unknown_is_refused_and_nothing_changes(
    tmp_path: Path, engine: Engine, state: str | None, status: int
):
    with _client(tmp_path, FakeBackend([])) as client:
        aid = _accept(client, engine)
        if state is not None:
            with Session(engine) as session, session.begin():  # sent outside applAI, or dropped
                move(session, session.get_one(Application, aid), state, Actor.CANDIDATE)
        posted = _tab(client, aid if state else aid + 100)

    assert posted.status_code == status
    assert _copilot(engine, aid) == (None, None, None, None)
    assert _get(engine, aid).state == (state or "created")


def test_an_offer_whose_form_url_is_not_found_is_listed_once_a_url_is_pasted(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()

    with _client(tmp_path, backend) as client:
        aid = _accept(client, engine, url=BOARD)  # its Google Jobs search first, then its page
        searched = client.post(
            f"/api/browser/apply-links/{aid}/failure", json={}, headers=EXTENSION
        )
        error, before = _get(engine, aid).form_url_error, _asked(client)
        pasted = client.put(f"/api/applications/{aid}/form-url", json={"url": PASTED})
        after = _asked(client)

    assert (searched.status_code, error, before) == (204, "page_http:404", [])
    assert pasted.status_code == 200
    assert after == [(aid, PASTED)]
    assert _agents(backend) == []  # the tab's read decides, not a form_reader of its own
