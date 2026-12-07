"""Fast apply, recorded (ADR 0012): the candidate turns it on with the offer's decision and
off on the application, while no send is queued. Passing the gates is another issue's."""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.app import create_app
from applai.database import open_database
from applai.models import Application, Label, Offer

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 3, 9, 30, tzinfo=UTC)
AT = datetime(2026, 12, 2, 18, 0)  # when an application stored by _fast_applying turned it on


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = open_database(tmp_path)
    yield engine
    engine.dispose()


@pytest.fixture
def client(tmp_path: Path, engine: Engine) -> Iterator[TestClient]:
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend", clock=lambda: NOW)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _offer(engine: Engine, state: str = "triaged") -> int:
    """An offer of the fictional Mésange Logistique, waiting for the candidate's decision."""
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url="https://jobs.example.org/mesange-logistique/data-engineer",
            title="Data engineer",
            company="Mésange Logistique",
            state=state,
        )
        session.add(offer)
        session.flush()
        return offer.id


def _fast_apply(client: TestClient, offer_id: int):
    return client.post(f"/api/offers/{offer_id}/decision", json={"decision": "fast_apply"})


def _application(engine: Engine) -> Application:
    with Session(engine) as session:
        return session.scalars(select(Application)).one()


def _fast_applying(engine: Engine, state: str, **values: Any) -> int:
    """An application with fast apply on in state, stored as such: only move() changes a state."""
    offer_id = _offer(engine, state="accepted")
    with Session(engine) as session, session.begin():
        application = Application(
            user_id=1, offer_id=offer_id, state=state, fast_apply_at=AT, **values
        )
        session.add(application)
        session.flush()
        return application.id


def _set(engine: Engine, application_id: int, **values: Any) -> None:
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, application_id)
        for name, value in values.items():
            setattr(application, name, value)


def test_the_adr_records_fast_apply_and_adr_0003_and_the_glossary_point_to_it():
    adr = ROOT / "docs" / "adr" / "0012-fast-apply-is-an-advance-send-authorization.md"
    text = adr.read_text(encoding="utf-8")
    assert text.startswith("# Fast apply is a send authorization given in advance")
    for rule in ("judge warning", "first problem", "fill_again", "409", "403", "accepted"):
        assert rule in text
    assert "0012-fast-apply-is-an-advance-send-authorization.md" in (
        ROOT / "docs" / "adr" / "0003-sending-is-a-human-decision.md"
    ).read_text(encoding="utf-8")
    assert "**Fast apply** (« Candidature express »):" in (ROOT / "GLOSSARY.md").read_text(
        encoding="utf-8"
    )


def test_fast_apply_accepts_the_offer_and_records_when_on_its_new_application(
    engine: Engine, client: TestClient
):
    offer_id = _offer(engine)

    response = _fast_apply(client, offer_id)

    assert response.status_code == 201
    application = _application(engine)
    assert (application.state, application.fast_apply_at) == ("created", NOW.replace(tzinfo=None))
    assert application.fast_apply_stopped is None
    with Session(engine) as session:
        assert session.get_one(Offer, offer_id).state == "accepted"
        [label] = session.scalars(select(Label)).all()
        assert (label.level, label.decision, label.correction) == ("offer", "fast_apply", False)


def test_an_offer_accepted_as_interested_has_no_fast_apply(engine: Engine, client: TestClient):
    offer_id = _offer(engine)

    response = client.post(f"/api/offers/{offer_id}/decision", json={"decision": "interested"})

    assert response.status_code == 201
    assert _application(engine).fast_apply_at is None
    [row] = client.get("/api/applications").json()["in_progress"]
    assert (row["fast_apply_at"], row["fast_apply_stopped"]) == (None, None)


def test_a_failed_save_of_fast_apply_writes_nothing_and_a_retry_works(
    tmp_path: Path, engine: Engine
):
    offer_id = _offer(engine)
    with engine.begin() as connection:  # the label's write fails, as a full disk would
        connection.exec_driver_sql(
            "CREATE TRIGGER fail_label BEFORE INSERT ON labels"
            " BEGIN SELECT RAISE(ABORT, 'disk full'); END"
        )
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend", clock=lambda: NOW)
    with TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False) as client:
        assert _fast_apply(client, offer_id).status_code == 500

        with Session(engine) as session:
            assert session.get_one(Offer, offer_id).state == "triaged"
            assert session.scalars(select(Application)).all() == []
        assert client.get("/api/review", params={"view": "to_review"}).status_code == 200

        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TRIGGER fail_label")
        assert _fast_apply(client, offer_id).status_code == 201
    assert _application(engine).fast_apply_at == NOW.replace(tzinfo=None)


def test_fast_apply_accepts_a_declined_offer_again_once_and_a_second_answers_409(
    engine: Engine, client: TestClient
):  # the candidate's decision wins over an earlier decline (#608)
    offer_id = _offer(engine, state="declined")

    assert _fast_apply(client, offer_id).status_code == 201
    assert _fast_apply(client, offer_id).status_code == 409

    with Session(engine) as session:
        assert len(session.scalars(select(Application)).all()) == 1
        assert len(session.scalars(select(Label)).all()) == 1
        assert session.get_one(Offer, offer_id).state == "accepted"


def test_fast_apply_is_refused_in_the_demo_and_writes_nothing(tmp_path: Path, engine: Engine):
    offer_id = _offer(engine)
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend", demo=True)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = _fast_apply(client, offer_id)

    assert response.status_code == 403
    with Session(engine) as session:
        assert session.get_one(Offer, offer_id).state == "triaged"
        assert session.scalars(select(Application)).all() == []
        assert session.scalars(select(Label)).all() == []


@pytest.mark.parametrize("state", ["created", "drafted", "form_checked", "validated"])
def test_turning_fast_apply_off_clears_it_while_no_send_is_queued(
    engine: Engine, client: TestClient, state: str
):
    application_id = _fast_applying(engine, state, fast_apply_stopped="judge_warning")

    response = client.delete(f"/api/applications/{application_id}/fast-apply")

    assert response.status_code == 204
    application = _application(engine)
    assert (application.state, application.fast_apply_at) == (state, None)
    assert application.fast_apply_stopped is None
    assert client.delete(f"/api/applications/{application_id}/fast-apply").status_code == 204


def test_turning_fast_apply_off_once_a_send_is_queued_answers_409_and_keeps_it(
    engine: Engine, client: TestClient
):
    authorized = datetime(2026, 12, 3, 9, 45)
    application_id = _fast_applying(engine, "validated", send_authorized_at=authorized)

    assert client.delete(f"/api/applications/{application_id}/fast-apply").status_code == 409
    assert client.delete(f"/api/applications/{application_id}/fast-apply").status_code == 409

    application = _application(engine)
    assert (application.fast_apply_at, application.send_authorized_at) == (AT, authorized)


def test_a_sent_application_keeps_its_fast_apply(engine: Engine, client: TestClient):
    application_id = _fast_applying(engine, "sent")

    assert client.delete(f"/api/applications/{application_id}/fast-apply").status_code == 409

    assert _application(engine).fast_apply_at == AT


def test_turning_fast_apply_off_on_no_application_answers_404(client: TestClient):
    assert client.delete("/api/applications/999/fast-apply").status_code == 404


def test_the_board_and_the_review_expose_fast_apply_and_why_it_stopped(
    engine: Engine, client: TestClient
):
    assert _fast_apply(client, _offer(engine)).status_code == 201
    application_id = _application(engine).id

    [row] = client.get("/api/applications").json()["in_progress"]
    review = client.get(f"/api/applications/{application_id}/review").json()
    for shown in (row, review):
        assert (shown["fast_apply_at"], shown["fast_apply_stopped"]) == (
            "2026-12-03T09:30:00Z", None,
        )  # fmt: skip

    _set(engine, application_id, fast_apply_stopped="judge_warning")

    [row] = client.get("/api/applications").json()["in_progress"]
    review = client.get(f"/api/applications/{application_id}/review").json()
    assert row["fast_apply_stopped"] == review["fast_apply_stopped"] == "judge_warning"


def test_the_board_says_when_a_send_is_queued_so_the_page_hides_the_cancel(
    engine: Engine, client: TestClient
):
    application_id = _fast_applying(engine, "validated")  # filled again: no send authorized
    [row] = client.get("/api/applications").json()["waiting"]
    assert row["send_authorized"] is False

    _set(engine, application_id, send_authorized_at=datetime(2026, 12, 3, 9, 45))

    [row] = client.get("/api/applications").json()["waiting"]
    assert row["send_authorized"] is True
    assert client.delete(f"/api/applications/{application_id}/fast-apply").status_code == 409
