"""A refusal read in a mail shows in the header until the candidate marks it seen (#966), against a
fake Graph and model, the real database and the real HTTP app."""

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fake_microsoft import FakeMicrosoft, Mail
from fake_microsoft import microsoft as microsoft  # fixture
from fastapi.testclient import TestClient
from reply_mails import (
    QUOTE,
    RECEIVED,
    REFUSAL,
    agent_answer,
    read_the_replies,
    reply_mail,
    sent_application,
)
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentResult, FakeBackend, Usage
from applai.models import Application, Offer
from applai.watch.page.logos import LOGOS_DIR

SECOND = "nous avons le regret de vous informer que votre candidature n'est pas retenue"
SEEN = {"received_at": f"{RECEIVED:%Y-%m-%dT%H:%M:%SZ}"}


def _unseen(client: TestClient) -> list[dict[str, Any]]:
    response = client.get("/api/refusals/unseen")
    assert response.status_code == 200
    return response.json()


def _seen(client: TestClient, app_id: int, body: dict[str, Any] = SEEN):
    return client.post(f"/api/applications/{app_id}/refusal/seen", json=body)


def _read_again(
    engine: Engine, tmp_path: Path, microsoft: FakeMicrosoft, app_id: int, quote: str
) -> None:
    """A second refusal mail for the application, doubtful, a quarter of an hour later."""
    microsoft.mails.append(
        Mail("reply-2", "talents@example.org", RECEIVED + timedelta(minutes=15), REFUSAL)
    )
    output = {"kind": "refusal", "applications": [app_id], "sure": False, "quote": quote}
    answer = AgentResult(output=output, usage=Usage(model="claude-haiku-5-5"))
    assert read_the_replies(engine, tmp_path, microsoft, FakeBackend([answer])) == []


@pytest.mark.parametrize(("sure", "state"), [(True, "refused"), (False, "sent")])
def test_a_refusal_read_in_a_mail_is_listed_with_its_state_quote_and_date(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient,
    sure: bool, state: str,
):  # fmt: skip
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    other = sent_application(engine, "Pivoine Analytics", "Analytics Engineer")
    microsoft.mails.append(reply_mail(REFUSAL))
    backend = FakeBackend([agent_answer("refusal", [app_id], sure=sure)])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert _unseen(client) == [{
        "id": app_id, "company": "Brindille", "title": "Data Engineer", "state": state,
        "refusal_received_at": f"{RECEIVED:%Y-%m-%dT%H:%M:%SZ}", "quote": QUOTE, "logo": None,
    }]  # fmt: skip
    assert other not in [row["id"] for row in _unseen(client)]


@pytest.mark.parametrize(
    ("own", "shown"), [("brindille-own.png", "brindille-own.png"), (None, "brindille.png")]
)
def test_a_refusal_has_its_offers_logo_else_the_one_kept_for_its_company(
    tmp_path: Path,
    engine: Engine,
    microsoft: FakeMicrosoft,
    client: TestClient,
    own: str | None,
    shown: str,
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, app_id).offer_id
        session.get_one(Offer, offer_id).logo = own
    (tmp_path / LOGOS_DIR).mkdir(exist_ok=True)
    (tmp_path / LOGOS_DIR / "brindille.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    microsoft.mails.append(reply_mail(REFUSAL))
    read_the_replies(engine, tmp_path, microsoft, FakeBackend([agent_answer("refusal", [app_id])]))

    assert [row["logo"] for row in _unseen(client)] == [shown]


def test_marking_it_seen_empties_the_list_moves_nothing_and_a_second_time_is_a_409(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(REFUSAL))
    read_the_replies(engine, tmp_path, microsoft, FakeBackend([agent_answer("refusal", [app_id])]))
    board = client.get("/api/applications").json()

    assert _seen(client, app_id).status_code == 204

    assert _unseen(client) == []
    assert client.get("/api/applications").json() == board  # « Vu » moves no application
    assert [r["id"] for r in board["refused"]] == [app_id]
    assert _seen(client, app_id).status_code == 409
    assert _unseen(client) == []


def test_a_second_refusal_mail_after_it_was_seen_lists_the_application_again_with_the_new_quote(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(REFUSAL))
    read_the_replies(
        engine, tmp_path, microsoft, FakeBackend([agent_answer("refusal", [app_id], sure=False)])
    )
    assert _seen(client, app_id).status_code == 204
    assert _unseen(client) == []

    _read_again(engine, tmp_path, microsoft, app_id, SECOND)

    [row] = _unseen(client)
    assert (row["id"], row["quote"]) == (app_id, SECOND)


def test_an_older_date_after_a_new_refusal_was_written_is_a_409_and_it_stays_listed(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(REFUSAL))
    read_the_replies(
        engine, tmp_path, microsoft, FakeBackend([agent_answer("refusal", [app_id], sure=False)])
    )
    _read_again(engine, tmp_path, microsoft, app_id, SECOND)  # while the first was on screen

    assert _seen(client, app_id, SEEN).status_code == 409

    [row] = _unseen(client)
    assert (row["id"], row["quote"]) == (app_id, SECOND)
    newer = {"received_at": row["refusal_received_at"]}
    assert _seen(client, app_id, newer).status_code == 204
    assert _unseen(client) == []


def test_confirming_a_probable_refusal_takes_it_off_the_list(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(REFUSAL))
    read_the_replies(
        engine, tmp_path, microsoft, FakeBackend([agent_answer("refusal", [app_id], sure=False)])
    )
    assert [row["state"] for row in _unseen(client)] == ["sent"]

    assert client.post(f"/api/applications/{app_id}/refusal").status_code == 204

    assert _unseen(client) == []
    assert _seen(client, app_id).status_code == 409


def test_undoing_a_refusal_takes_it_off_the_list(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(REFUSAL))
    read_the_replies(engine, tmp_path, microsoft, FakeBackend([agent_answer("refusal", [app_id])]))
    assert len(_unseen(client)) == 1

    assert client.delete(f"/api/applications/{app_id}/refusal").status_code == 204

    assert _unseen(client) == []


def test_a_refusal_the_candidate_marks_without_any_mail_creates_no_row(
    engine: Engine, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")

    assert client.post(f"/api/applications/{app_id}/refusal").status_code == 204

    assert _unseen(client) == []
    assert _seen(client, app_id).status_code == 409


def test_marking_an_unknown_application_seen_is_a_404(client: TestClient):
    assert _seen(client, 999).status_code == 404
