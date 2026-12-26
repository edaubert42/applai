"""The false corrections copilot's sends recorded before #1433, their read listing no field: a data
migration removes them from the real database, upgraded from the revision before it."""

from datetime import datetime
from typing import Any

import pytest
from alembic import command
from copilot_sending import FILLED, NOON, PAGE1, Env, autonomy_levels, copilot_post, sending_app
from copilot_sending import env as env  # fixture
from fastapi.testclient import TestClient
from helpers import alembic_config
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.database import open_database
from applai.models import Application, DraftAnswer, Label, SendCorrection, StateChange

BEFORE = "0076"  # the revision before the repair
# A read none of whose fields the form has: every filled field is recorded as emptied, as a read
# that listed no field was.
OTHER = {"fields": [{"label": "Rechercher", "value": ""}]}
NO_FIELD: list[dict[str, Any]] = [{"fields": []}]
APPLAI = {"Origin": "http://127.0.0.1"}
SENT = ("application", "sent", False)


def _set(engine: Engine, app_id: int, **columns: Any) -> None:
    with Session(engine) as session, session.begin():
        for name, value in columns.items():
            setattr(session.get_one(Application, app_id), name, value)


def _falsely_corrected(engine: Engine, client: TestClient, **more: Any) -> int:
    """A copilot application sent on a read that listed no field, as recorded before #1433."""
    app_id, _ = sending_app(engine, **more)
    assert copilot_post(client, app_id, "sent", OTHER) == 204
    _set(engine, app_id, copilot_fields=NO_FIELD)
    return app_id


def _sent_by_the_extension(engine: Engine, client: TestClient, **more: Any) -> int:
    app_id, _ = sending_app(
        engine, "validated", filled_fields=FILLED, send_authorized_at=datetime(2026, 12, 7), **more
    )
    assert client.post(f"/api/browser/sends/{app_id}", json=OTHER).status_code == 204
    return app_id


def _repair(engine: Engine, data_dir: Any) -> None:
    """Take the database back to the revision before the repair, then open it: it upgrades."""
    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), BEFORE)
    open_database(data_dir).dispose()


def _stored(engine: Engine, app_id: int) -> tuple[str | None, list[Any], list[Any]]:
    """The application's read error, its corrections and its labels."""
    with Session(engine) as session:
        corrections = session.execute(
            select(SendCorrection.label, SendCorrection.filled, SendCorrection.sent)
            .where(SendCorrection.application_id == app_id)
            .order_by(SendCorrection.id)
        )
        labels = session.execute(
            select(Label.level, Label.decision, Label.correction)
            .where(Label.application_id == app_id)
            .order_by(Label.id)
        )
        return (
            session.get_one(Application, app_id).send_read_error,
            [tuple(row) for row in corrections],
            [tuple(row) for row in labels],
        )


def test_the_repair_removes_the_false_corrections_and_labels_and_the_levels_stop_counting_them(
    env: Env,
):
    data_dir, engine, _, client, _ = env
    app_id = _falsely_corrected(engine, client)
    levels = autonomy_levels(client)
    assert (levels["answers"], levels["application"]) == ((2, 2), (1, 1))
    assert len(_stored(engine, app_id)[1]) == len(FILLED)

    _repair(engine, data_dir)

    assert _stored(engine, app_id) == ("send_not_read", [], [SENT])
    levels = autonomy_levels(client)
    assert (levels["answers"], levels["application"]) == ((0, 0), (0, 0))
    review = client.get(f"/api/applications/{app_id}/review").json()
    assert (review["state"], review["send_read_error"], review["send_corrections"]) == (
        "sent",
        "send_not_read",
        [],
    )


@pytest.mark.parametrize("since", ["refused", "refusal undone"])
def test_the_repair_keeps_every_label_from_before_the_send_whatever_followed_it(
    env: Env, since: str
):
    data_dir, engine, _, client, _ = env
    app_id, _ = sending_app(engine)
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, app_id).offer_id
        answer = session.scalars(
            select(DraftAnswer.id).where(DraftAnswer.application_id == app_id)
        ).first()
        session.add_all(  # checked at each gate, then taken over in its tab (ADR 0023)
            Label(
                user_id=1,
                offer_id=offer_id,
                application_id=app_id,
                level=level,
                decision=decision,
                reasons=[],
                correction=decision == "edited",
                answer_id=answer if level == "answers" else None,
                created_at=NOON.replace(tzinfo=None, year=2025),
            )
            for level, decision in [
                ("offer", "interested"),
                ("answers", "edited"),
                ("cv", "accepted"),
                ("form", "accepted"),
                ("application", "validated"),
            ]
        )
    before = _stored(engine, app_id)[2]
    assert copilot_post(client, app_id, "sent", OTHER) == 204
    _set(engine, app_id, copilot_fields=NO_FIELD)
    refusal = f"/api/applications/{app_id}/refusal"
    assert client.post(refusal, headers=APPLAI).status_code == 204
    if since == "refusal undone":  # a second move to sent, after the false labels
        assert client.delete(refusal, headers=APPLAI).status_code == 204

    _repair(engine, data_dir)

    assert _stored(engine, app_id) == ("send_not_read", [], [*before, SENT])


def test_the_repair_leaves_alone_a_read_that_lists_a_field_and_what_the_extension_sent(env: Env):
    data_dir, engine, _, client, _ = env
    one_field, two_pages = sending_app(engine)[0], sending_app(engine)[0]
    assert copilot_post(client, one_field, "sent", {"fields": PAGE1[:1]}) == 204
    assert copilot_post(client, two_pages, "fields", {"fields": PAGE1}) == 204
    assert copilot_post(client, two_pages, "sent", {"fields": []}) == 204
    extension = _sent_by_the_extension(engine, client, copilot=False)
    # Validated, then clicked on in copilot: sent by the extension all the same.
    clicked = _sent_by_the_extension(engine, client, copilot_fields=NO_FIELD)
    kept = [one_field, two_pages, extension, clicked]
    before = [_stored(engine, app_id) for app_id in kept]
    assert [len(corrections) for _, corrections, _ in before] == [4, 2, 5, 5]

    _repair(engine, data_dir)

    assert [_stored(engine, app_id) for app_id in kept] == before


def test_the_repair_leaves_alone_a_form_with_no_filled_value_one_not_sent_and_one_not_read(
    env: Env,
):
    data_dir, engine, _, client, _ = env
    blank = [{"field": 1, "value": ""}, {"field": 4, "unfilled": "option_missing"}]
    empty = _falsely_corrected(engine, client, filled_fields=blank)
    waiting, never_read = sending_app(engine)[0], sending_app(engine)[0]
    assert copilot_post(client, waiting, "unconfirmed", {"fields": []}) == 204
    assert copilot_post(client, never_read, "sent", {"read_error": True}) == 204
    kept = [empty, waiting, never_read]
    before = [_stored(engine, app_id) for app_id in kept]

    _repair(engine, data_dir)

    assert [_stored(engine, app_id) for app_id in kept] == before
    assert before == [
        (None, [], [SENT, ("application", "validated", False)]),
        (None, [], []),
        ("send_not_read", [], [SENT]),
    ]


def test_the_repair_keeps_the_state_and_its_history_and_a_second_run_changes_nothing(env: Env):
    data_dir, engine, _, client, _ = env
    app_id = _falsely_corrected(engine, client)
    history = select(StateChange.from_state, StateChange.to_state, StateChange.actor)

    _repair(engine, data_dir)
    first = _stored(engine, app_id)
    _repair(engine, data_dir)

    assert _stored(engine, app_id) == first
    with Session(engine) as session:
        assert session.get_one(Application, app_id).state == "sent"
        assert [tuple(row) for row in session.execute(history)] == [("filled", "sent", "candidate")]
