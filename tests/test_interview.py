"""The candidate records an interview (#1374) or an exchange with the company (#1391) on a sent
application: a fact, never a state."""

import itertools
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fake_microsoft import FakeMicrosoft
from fake_microsoft import microsoft as microsoft  # fixture
from fastapi import FastAPI
from fastapi.testclient import TestClient
from reply_mails import (
    QUOTE,
    REFUSAL,
    agent_answer,
    application_of,
    board_row,
    changes_after_send,
    read_the_replies,
    reply_mail,
    sent_application,
)
from sqlalchemy import Engine, event
from sqlalchemy.orm import Session

from applai.agents import FakeBackend
from applai.app import create_app
from applai.models import CompanyRating

NOW = datetime(2026, 12, 16, 9, 30, tzinfo=UTC)
AT, STORED = "2026-12-16T09:30:00Z", NOW.replace(tzinfo=None)
EACH_FACT = pytest.mark.parametrize("fact", ["interview", "exchange"])


@pytest.fixture
def client(tmp_path: Path, engine: Engine):
    times = itertools.count()
    app = create_app(
        tmp_path,
        frontend_dir=tmp_path / "no-frontend",
        # One hour more at each read, so a second write of the date would show.
        clock=lambda: NOW + timedelta(hours=next(times)),
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _record(client: TestClient, app_id: int, fact: str = "interview") -> int:
    return client.post(f"/api/applications/{app_id}/{fact}").status_code


def _cancel(client: TestClient, app_id: int, fact: str = "interview") -> int:
    return client.delete(f"/api/applications/{app_id}/{fact}").status_code


def _placed(client: TestClient, app_id: int, fact: str = "interview") -> tuple[str, str | None]:
    group, row = board_row(client, app_id)
    return group, row[f"{fact}_at"]


@EACH_FACT
def test_a_fact_is_dated_without_a_state_change_and_its_undo_puts_it_back_in_sent(
    engine: Engine, client: TestClient, fact: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")

    assert _record(client, app_id, fact) == 204

    assert changes_after_send(engine, app_id) == []
    assert _placed(client, app_id, fact) == (f"{fact}s", AT)
    assert client.get("/api/applications").json()["sent"] == []

    assert _cancel(client, app_id, fact) == 204

    assert _placed(client, app_id, fact) == ("sent", None)
    assert changes_after_send(engine, app_id) == []


def test_an_interview_row_carries_its_companys_glassdoor_rating_as_the_other_groups_do(
    engine: Engine, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    page = "https://jobs.example.org/glassdoor/brindille"
    rating = CompanyRating(
        user_id=1,
        company="Brindille",
        names=["brindille"],
        rating=4.3,
        url=page,
        read_at=STORED,
        due_at=STORED,
    )
    with Session(engine) as session, session.begin():
        session.add(rating)

    assert _record(client, app_id) == 204

    group, row = board_row(client, app_id)
    assert (group, row["glassdoor"]) == ("interviews", {"rating": 4.3, "url": page})


@EACH_FACT
@pytest.mark.parametrize("state", ["validated", "refused", "dropped"])
def test_a_fact_on_an_application_that_is_not_sent_is_a_409_that_changes_nothing(
    engine: Engine, client: TestClient, state: str, fact: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer", state=state)

    assert (_record(client, app_id, fact), _cancel(client, app_id, fact)) == (409, 409)

    application = application_of(engine, app_id)
    assert (application.state, getattr(application, f"{fact}_at")) == (state, None)
    assert (_record(client, 999_999, fact), _cancel(client, 999_999, fact)) == (404, 404)


@EACH_FACT
def test_a_second_record_or_an_undo_of_nothing_is_a_409(
    engine: Engine, client: TestClient, fact: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")

    assert _cancel(client, app_id, fact) == 409
    assert (_record(client, app_id, fact), _record(client, app_id, fact)) == (204, 409)
    assert getattr(application_of(engine, app_id), f"{fact}_at") == STORED


@EACH_FACT
def test_two_overlapping_records_leave_the_first_date_and_answer_the_second_409(
    engine: Engine, client: TestClient, fact: str
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    both = threading.Barrier(2, timeout=10)

    def begin(*_: Any) -> None:
        both.wait()  # neither reads the application before both have begun

    served = cast(FastAPI, client.app).state.engine
    event.listen(served, "begin", begin)
    try:
        answers: list[int] = []
        threads = [
            threading.Thread(target=lambda: answers.append(_record(client, app_id, fact)))
            for _ in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
    finally:
        event.remove(served, "begin", begin)

    assert sorted(answers) == [204, 409]
    assert getattr(application_of(engine, app_id), f"{fact}_at") == STORED


@EACH_FACT
@pytest.mark.parametrize("refusal", ["by hand", "mail"])
def test_a_refusal_after_a_fact_keeps_it_and_the_undo_puts_it_back_in_its_group(
    tmp_path: Path,
    engine: Engine,
    client: TestClient,
    microsoft: FakeMicrosoft,
    refusal: str,
    fact: str,
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    assert _record(client, app_id, fact) == 204

    if refusal == "by hand":
        assert client.post(f"/api/applications/{app_id}/refusal").status_code == 204
    else:
        microsoft.mails.append(reply_mail(REFUSAL))
        backend = FakeBackend([agent_answer("refusal", [app_id])])
        assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert _placed(client, app_id, fact) == ("refused", AT)
    assert client.delete(f"/api/applications/{app_id}/refusal").status_code == 204
    assert _placed(client, app_id, fact) == (f"{fact}s", AT)


def test_a_doubtful_refusal_leaves_it_in_interviews_with_its_quote(
    tmp_path: Path, engine: Engine, client: TestClient, microsoft: FakeMicrosoft
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    assert _record(client, app_id) == 204
    microsoft.mails.append(reply_mail(REFUSAL))
    backend = FakeBackend([agent_answer("refusal", [app_id], sure=False)])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    group, row = board_row(client, app_id)
    assert (group, row["interview_at"], row["refusal_quote"]) == ("interviews", AT, QUOTE)
