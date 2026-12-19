"""On copilot, the side panel shows the CV's title line, kept or edited past drafted: an edit is
checked by the rules, cv.pdf is rendered again with it, a failed render keeps the old headline and
PDF (#1095). Outside copilot the route stays closed past drafted. Real SQLite, migrations and app.

Paths covered: a first edit, a refused edit, a failed render then a retry, two overlapping edits,
Drafting's or CV tailoring's lock held by another run, a second « Garder »."""

import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session
from test_cv_tailoring import (  # type: ignore[import-not-found]
    BULLETS,
    _change,  # pyright: ignore[reportPrivateUsage]
    _drafted,  # pyright: ignore[reportPrivateUsage]
    _tailored,  # pyright: ignore[reportPrivateUsage]
    _text,  # pyright: ignore[reportPrivateUsage]
)
from test_cv_tailoring import data_dir as data_dir  # type: ignore[import-not-found]  # fixture
from test_filling import _client  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_filling_cv import _headline  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

from applai.models import Application, CvChange, Label, Offer
from applai.orchestrator import Actor, ApplicationState, move
from applai.texts.correct import CV_LEVEL

HEADLINE = "Développeur IA"  # Example Labs's tailored title line
OLD_PDF = b"%PDF-1.4 the CV attached before"
LONG = _change("reword", f"{BULLETS}[0]", text=" ".join(["données"] * 900) + ".", facts=("F3",))


TAKEN = {"copilot_at": datetime(2026, 12, 19, 9), "copilot_tab_id": 7, "copilot_language": "fr"}


def _copilot(
    engine: Engine,
    data_dir: Path,
    state: str,
    *changes: dict[str, Any],
    copilot: bool = True,
    tailored: bool = True,
) -> int:
    """Example Labs's application, its CV tailored (or not), in state, taken by copilot (or
    not), its changes accepted and its cv.pdf already attached."""
    results = [_tailored(*changes, headline=HEADLINE)] if tailored else []
    aid = _drafted(engine, data_dir, *results, title="Développeur IA", company="Example Labs")
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, aid)
        for name, value in (TAKEN if copilot else {}).items():
            setattr(application, name, value)
        move(session, application, ApplicationState.ANSWERS_CHECKED, Actor.CANDIDATE)
        if state == "filled":
            move(session, application, ApplicationState.FILLED, Actor.FILLING)
        session.execute(update(CvChange).values(status="accepted"))
    directory = data_dir / "applications" / str(aid)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "cv.pdf").write_bytes(OLD_PDF)
    return aid


def _edit(client: TestClient, aid: int, text: str) -> Any:
    return client.post(f"/api/applications/{aid}/cv/headline", json={"text": text})


def _pdf(data_dir: Path, aid: int) -> bytes:
    return (data_dir / "applications" / str(aid) / "cv.pdf").read_bytes()


def _kept(engine: Engine, aid: int) -> tuple[str | None, list[tuple[str, bool]]]:
    """The application's headline, and its CV labels: decision and correction."""
    with Session(engine) as session:
        query = select(Label).where(Label.application_id == aid, Label.level == CV_LEVEL)
        labels = session.scalars(query.order_by(Label.id))
        return session.get_one(Application, aid).cv_headline, [
            (label.decision, label.correction) for label in labels
        ]


def _status(client: TestClient, engine: Engine, aid: int) -> Any:
    with Session(engine) as session:
        url = session.get_one(Offer, session.get_one(Application, aid).offer_id).url
    return client.get("/api/browser/copilot", params={"url": url}).json()


def test_the_status_shows_the_headline_and_the_sources_line_when_not_tailored(
    engine: Engine, data_dir: Path
):
    tailored = _copilot(engine, data_dir, "filled")
    untailored = _copilot(engine, data_dir, "filled", tailored=False)

    with _client(data_dir) as client:
        assert _status(client, engine, tailored)["cv_title_line"] == HEADLINE
        assert _status(client, engine, untailored)["cv_title_line"] == _headline("fr", "permanent")


@pytest.mark.parametrize("state", ["answers_checked", "filled"])
def test_an_edit_past_drafted_on_copilot_is_kept_labeled_and_rendered(
    engine: Engine, data_dir: Path, state: str
):
    aid = _copilot(engine, data_dir, state)

    with _client(data_dir) as client:
        edited = _edit(client, aid, "Ingénieur IA")
        assert edited.status_code == 200, edited.text
        assert edited.json()["cv_headline"] == "Ingénieur IA"
        assert _status(client, engine, aid)["cv_title_line"] == "Ingénieur IA"

    assert _kept(engine, aid) == ("Ingénieur IA", [("edited", True)])
    assert "Ingénieur IA" in _text(_pdf(data_dir, aid)) and HEADLINE not in _text(
        _pdf(data_dir, aid)
    )


def test_a_headline_a_rule_refuses_is_a_409_and_nothing_changes(engine: Engine, data_dir: Path):
    aid = _copilot(engine, data_dir, "filled")

    with _client(data_dir) as client:
        refused = _edit(client, aid, "Stage - Développeur IA")

    assert refused.status_code == 409 and "contract word" in refused.json()["detail"]
    assert _kept(engine, aid) == (HEADLINE, [])
    assert _pdf(data_dir, aid) == OLD_PDF


def test_a_failed_render_keeps_the_headline_and_pdf_and_a_retry_renders_once(
    engine: Engine, data_dir: Path
):
    aid = _copilot(engine, data_dir, "filled", LONG)  # its accepted reword: over one page

    with _client(data_dir) as client:
        failed = _edit(client, aid, "Ingénieur IA")
        assert failed.status_code == 409 and "cv_over_one_page" in failed.json()["detail"]
        assert _kept(engine, aid) == (HEADLINE, []) and _pdf(data_dir, aid) == OLD_PDF
        with Session(engine) as session, session.begin():  # the candidate rejects the reword
            session.execute(update(CvChange).values(status="rejected"))
        again = _edit(client, aid, "Ingénieur IA")

    assert again.status_code == 200, again.text
    assert _kept(engine, aid) == ("Ingénieur IA", [("edited", True)])
    assert "Ingénieur IA" in _text(_pdf(data_dir, aid))


def test_two_overlapping_edits_leave_the_pdf_of_the_last_stored_headline(
    engine: Engine, data_dir: Path
):
    aid = _copilot(engine, data_dir, "filled")
    start = threading.Barrier(2)

    with _client(data_dir) as client:

        def edit(text: str) -> int:
            start.wait(5)
            return _edit(client, aid, text).status_code

        threads = [threading.Thread(target=edit, args=(t,)) for t in ("Ingénieur IA", "Expert IA")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)

    headline, labels = _kept(engine, aid)
    assert headline in ("Ingénieur IA", "Expert IA")
    assert len(labels) in (1, 2) and headline in _text(_pdf(data_dir, aid))


@pytest.mark.parametrize("agent", ["drafting", "cv_tailoring"])
def test_an_edit_while_another_run_holds_the_application_is_refused(
    engine: Engine, data_dir: Path, agent: str
):
    aid = _copilot(engine, data_dir, "filled")

    with _client(data_dir) as client:
        with client.app.state.watch.runner.lock(agent, application_id=aid):  # type: ignore[attr-defined]
            refused = _edit(client, aid, "Ingénieur IA")
        assert refused.status_code == 409
        assert _kept(engine, aid) == (HEADLINE, []) and _pdf(data_dir, aid) == OLD_PDF
        assert _edit(client, aid, "Ingénieur IA").status_code == 200  # once it is free

    assert _kept(engine, aid) == ("Ingénieur IA", [("edited", True)])


def test_garder_records_one_accepted_label_and_a_second_click_adds_none(
    engine: Engine, data_dir: Path
):
    aid = _copilot(engine, data_dir, "filled")

    with _client(data_dir) as client:
        first = client.post(f"/api/applications/{aid}/cv/headline/keep")
        second = client.post(f"/api/applications/{aid}/cv/headline/keep")

    assert (first.status_code, second.status_code) == (204, 204)
    assert _kept(engine, aid) == (HEADLINE, [("accepted", False)])
    assert _pdf(data_dir, aid) == OLD_PDF


def test_outside_copilot_the_route_refuses_an_edit_past_drafted(engine: Engine, data_dir: Path):
    aid = _copilot(engine, data_dir, "filled", copilot=False)

    with _client(data_dir) as client:
        refused = _edit(client, aid, "Ingénieur IA")

    assert refused.status_code == 409 and "not drafted" in refused.json()["detail"]
    assert _kept(engine, aid) == (HEADLINE, []) and _pdf(data_dir, aid) == OLD_PDF


def test_a_missing_cv_source_leaves_the_status_working_without_a_title_line(
    engine: Engine, data_dir: Path
):
    aid = _copilot(engine, data_dir, "filled", tailored=False)
    (data_dir / "cv" / "cv_fr.yaml").write_text("not: a cv source\n")
    with Session(engine) as session:
        url = session.get_one(Offer, session.get_one(Application, aid).offer_id).url

    with _client(data_dir) as client:
        response = client.get("/api/browser/copilot", params={"url": url})

    assert response.status_code == 200, response.text
    assert response.json()["cv_title_line"] is None and response.json()["application_id"] == aid


def test_garder_records_even_when_a_cv_change_was_accepted(engine: Engine, data_dir: Path):
    aid = _copilot(engine, data_dir, "filled")
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, aid).offer_id
        session.add(
            Label(
                user_id=1,
                offer_id=offer_id,
                application_id=aid,
                level=CV_LEVEL,
                decision="accepted",
                reasons=[],
                correction=False,
            )
        )

    with _client(data_dir) as client:
        assert client.post(f"/api/applications/{aid}/cv/headline/keep").status_code == 204

    assert _kept(engine, aid)[1] == [("accepted", False), ("accepted", False)]
