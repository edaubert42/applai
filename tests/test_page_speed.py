"""What keeps the pages fast (#1584): what a list reads of the database, the indexes behind it, the
files parsed once, and Notion's rows matched by an index that follows a rename."""

import os
import re
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from demo_profile import profile_without_cv_sources
from fake_notion import NOTION_YAML, FakeNotion, notion_row
from fake_notion import data_dir as data_dir  # fixture
from fake_notion import notion as notion  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session

from applai.models import AgentRun, Application, MailRead, Offer, Triage
from applai.notion.config import load_config
from applai.offers.quota import load_limits
from applai.profile import load_profile
from applai.settings import review_min_score
from applai.watch.details import ALERT_ONLY
from applai.watch.notion import sync_notion

NOON = datetime(2026, 11, 20, 12, 0)


def _run(offer_id: int) -> AgentRun:
    return AgentRun(
        user_id=1,
        offer_id=offer_id,
        agent="triage",
        model="claude-haiku-5-5",
        started_at=NOON,
        duration_ms=1,
        outcome="ok",
    )


def _offer(slug: str, description: str, **more: Any) -> Offer:
    url = f"https://jobs.example.org/{slug}"
    return Offer(
        user_id=1,
        url=url,
        title="Data engineer",
        company="Norvane",
        description=description,
        **more,
    )


@contextmanager
def _statements() -> Generator[list[str]]:
    """The SQL every engine runs meanwhile."""
    seen: list[str] = []

    def note(_c: object, _cursor: object, statement: str, *_: object) -> None:
        seen.append(statement)

    event.listen(Engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(Engine, "before_cursor_execute", note)


def test_the_lists_give_the_stored_contract_without_loading_a_description(
    engine: Engine, client: TestClient
):
    with Session(engine) as session, session.begin():
        read = _offer("read", "Poste en CDI à Paris.", state="triaged")
        alert = _offer("alert", f"{ALERT_ONLY} CDI à Paris.", state="triaged")
        kept = _offer("kept", "Poste en CDI.", state="later")
        out = _offer("out", "Poste en CDI.", state="screened_out")
        sent = _offer("sent", "Poste en CDI.", state="accepted")
        old = _offer("old", "Poste en CDI.", origin="old_workflow", notion_status="Refus")
        session.add_all([read, alert, kept, out, sent, old])
        session.flush()
        session.add(Application(user_id=1, offer_id=sent.id, state="sent"))
        for offer in (read, alert):
            run = _run(offer.id)
            session.add(run)
            session.flush()
            session.add(
                Triage(
                    user_id=1,
                    offer_id=offer.id,
                    agent_run_id=run.id,
                    score=80,
                    tags={},
                    about="",
                    mission=[],
                    pros=[],
                    cons=[],
                )
            )

    with _statements() as statements:
        views = {
            view: client.get("/api/review", params={"view": view}).json()
            for view in ("to_review", "later", "screened_out")
        }
        board = client.get("/api/applications").json()

    cards = [card for cards in views.values() for card in cards]
    assert [len(cards) for cards in views.values()] == [2, 1, 1]
    # The text is still known to be the alert's alone.
    assert [card["full_text_read"] for card in views["to_review"]] == [True, False]
    rows = [row for group in board.values() for row in group]
    assert len(rows) == 2
    assert {item["contract_type"] for item in [*cards, *rows]} == {"permanent"}
    assert any("FROM offers" in statement for statement in statements)
    # Only its first words are compared, in SQL: coalesce(offers.description, ...) LIKE ...
    assert [s for s in statements if re.search(r"(?<!coalesce\()offers\.description", s)] == []


def test_the_services_load_no_whole_offer_agent_run_or_mail(engine: Engine, client: TestClient):
    with Session(engine) as session, session.begin():
        offer = _offer("read", "Poste.", source="alert_wttj")
        session.add(offer)
        session.flush()
        session.add(_run(offer.id))
        session.add(
            MailRead(
                user_id=1,
                message_id="m1",
                sender="alerts@example.org",
                received_at=NOON,
                kind="alert",
                read_at=NOON,
            )
        )
    loaded: list[object] = []

    def note(target: object, _context: object) -> None:
        loaded.append(target)

    models = (Offer, AgentRun, MailRead)
    for model in models:
        event.listen(model, "load", note)
    try:
        services = client.get("/api/services").json()
    finally:
        for model in models:
            event.remove(model, "load", note)

    [site] = [row for row in services["sites"] if row["id"] == "alert_wttj"]
    assert site["counts"]["new"] == 1
    assert loaded == []


@pytest.mark.parametrize(
    ("query", "index"),
    [
        ("offers WHERE user_id = 1 AND state = 'triaged'", "ix_offers_user_state"),
        ("offers WHERE user_id = 1 ORDER BY created_at", "ix_offers_user_created"),
        (
            "offers WHERE reread_requested_at IS NOT NULL ORDER BY reread_requested_at, id",
            "ix_offers_reread_requested_at",
        ),
        ("applications WHERE user_id = 1 AND state = 'sent'", "ix_applications_user_state"),
        ("state_changes WHERE application_id = 1", "ix_state_changes_application_id"),
        (
            "state_changes WHERE user_id = 1 AND from_state = 'new' AND to_state = 'described'",
            "ix_state_changes_user_states",
        ),
        (
            "agent_runs WHERE user_id = 1 AND agent = 'triage' ORDER BY started_at",
            "ix_agent_runs_user_agent_started",
        ),
        (
            "labels WHERE user_id = 1 AND level = 'offer' AND decision = 'later'",
            "ix_labels_user_level_decision",
        ),
        ("labels WHERE application_id = 1", "ix_labels_application_id"),
        (
            "mails_read WHERE user_id = 1 AND kind = 'alert' AND sender = 'a@example.org'",
            "ix_mails_read_user_kind_sender",
        ),
        ("mails_read WHERE user_id = 1 ORDER BY read_at DESC", "ix_mails_read_user_read_at"),
        ("scans WHERE user_id = 1 ORDER BY started_at DESC", "ix_scans_user_started"),
        (
            "company_replies WHERE user_id = 1 AND cleared_at IS NULL",
            "ix_company_replies_user_cleared",
        ),
    ],
)
def test_a_hot_query_goes_through_its_index(engine: Engine, query: str, index: str):
    with engine.connect() as connection:
        plan = connection.exec_driver_sql(f"EXPLAIN QUERY PLAN SELECT * FROM {query}").all()

    assert any(index in str(step) for step in plan), plan


def test_a_connection_syncs_at_checkpoints_and_sorts_in_memory(engine: Engine):
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA synchronous").scalar() == 1  # NORMAL
        assert connection.exec_driver_sql("PRAGMA temp_store").scalar() == 2  # MEMORY


def _status_property(folder: Path) -> str:
    return load_config(folder).properties.status


def _first_limit(folder: Path) -> int:
    return load_limits(folder)[0].max


def _first_name(folder: Path) -> str:
    return load_profile(folder).identity.first_name


@pytest.mark.parametrize(
    ("name", "text", "old", "new", "read"),
    [
        ("settings.yaml", "review_min_score: 60\n", "60", "70", review_min_score),
        ("notion.yaml", NOTION_YAML, "Statut", "Statue", _status_property),
        (
            "company_limits.yaml",
            "- {company: Norvane, max: 3, days: 90}\n",
            "max: 3",
            "max: 4",
            _first_limit,
        ),
        (
            "profile.yaml",
            profile_without_cv_sources(),
            "Jeanne",
            "Jeanna",
            _first_name,
        ),
    ],
)
def test_a_yaml_file_is_parsed_once_until_an_edit_which_applies_at_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    text: str,
    old: str,
    new: str,
    read: Callable[[Path], object],
):
    parsed: list[object] = []
    load = yaml.load

    def counted(stream: Any, Loader: Any) -> Any:
        parsed.append(stream)
        return load(stream, Loader=Loader)

    monkeypatch.setattr(yaml, "load", counted)
    path = tmp_path / name
    # A comment of this test's own: another test may have read the same bytes in this process.
    path.write_text(f"{text}# {tmp_path}\n")
    before, written = read(tmp_path), path.stat()
    assert read(tmp_path) == before
    assert len(parsed) == 1

    assert old in text and len(old) == len(new)
    path.write_text(path.read_text().replace(old, new, 1))
    os.utime(path, ns=(written.st_atime_ns, written.st_mtime_ns))  # same size, same date

    assert read(tmp_path) != before


@pytest.mark.parametrize("title", ["Data engineer", "Data engineer senior"])
def test_a_row_is_matched_by_the_title_an_offer_has_now_not_the_one_a_row_before_changed(
    engine: Engine, notion: FakeNotion, title: str
):
    first, second = "https://jobs.example.org/one", "https://careers.example.org/two"
    with Session(engine) as session, session.begin():
        session.add(Offer(user_id=1, url=first, title="Data engineer", company="Norvane"))
    notion.rows = [
        notion_row(first, "Data engineer senior", "Norvane", "Entretien"),
        notion_row(second, title, "Norvane", "Entretien"),
    ]

    with Session(engine) as session, session.begin():
        sync_notion(session, base_url=notion.url)

    with Session(engine) as session:
        offers = {offer.url: offer.title for offer in session.scalars(select(Offer))}
    own = {second: title} if title == "Data engineer" else {}  # the new title is the first offer's
    assert offers == {first: "Data engineer senior", **own}
