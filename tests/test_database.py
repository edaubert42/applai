import sqlite3
import subprocess
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing
from datetime import datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from helpers import alembic_config, git
from sqlalchemy import Engine, create_engine, inspect, select
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from applai.database import BUSY_TIMEOUT_MS, DatabaseError, open_database
from applai.models import Application, Base, Label, Offer, StateChange
from applai.trace import application_trace

TABLES = {
    "offers", "applications", "state_changes", "agent_runs", "triages", "mails_read",
    "labels", "linkedin_reads", "scans", "draft_answers", "cv_changes", "writing_rules",
    "supervisions", "send_corrections", "company_ratings", "ats_searches", "choice_answers",
    "street_answers", "linkedin_searches", "linkedin_stops", "alert_stops", "interview_rounds",
    "training_questions", "training_attempts", "linkedin_requests", "company_replies",
}  # fmt: skip
# From 0004, 0008 to 0010, 0017, 0023, 0030, 0036, 0042, 0049, 0054, 0060, 0062, 0075, 0076, 0080,
# 0083, 0087, 0089, 0090.
LATER_TABLES = {
    "mails_read", "labels", "linkedin_reads", "scans", "draft_answers", "cv_changes",
    "writing_rules", "supervisions", "send_corrections", "company_ratings", "ats_searches",
    "choice_answers", "street_answers", "linkedin_searches", "linkedin_stops", "alert_stops",
    "interview_rounds", "training_questions", "training_attempts", "linkedin_requests",
    "company_replies",
}  # fmt: skip
OFFER_URL = "https://jobs.example.org/brindille-logistique/data-engineer"

type Opener = Callable[..., Engine]


@pytest.fixture
def open_db() -> Iterator[Opener]:
    """open_database, with every engine it returns disposed after the test."""
    engines: list[Engine] = []

    def _open(*args: Path) -> Engine:
        engines.append(open_database(*args))
        return engines[-1]

    yield _open
    for engine in engines:
        engine.dispose()


def _head() -> str:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    assert head is not None
    return head


def _revision(path: Path) -> str | None:
    engine = create_engine(URL.create("sqlite", database=str(path)))
    with engine.connect() as connection:
        revision = MigrationContext.configure(connection).get_current_revision()
    engine.dispose()
    return revision


def _backups(data_dir: Path) -> list[str]:
    return sorted(path.name for path in data_dir.glob("applai.db.bak-*"))


def _offer(user_id: int = 1) -> Offer:
    return Offer(
        user_id=user_id, url=OFFER_URL, title="Data engineer", company="Brindille Logistique"
    )


def _notes(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as connection:
        return [text for (text,) in connection.execute("SELECT text FROM notes")]


def test_an_empty_directory_gets_a_database_at_head_whose_tables_all_have_a_user_id(
    tmp_path: Path, open_db: Opener
):
    engine = open_db(tmp_path)

    assert (tmp_path / "applai.db").is_file()
    assert _revision(tmp_path / "applai.db") == _head()
    tables = set(inspect(engine).get_table_names()) - {"alembic_version"}
    assert tables == TABLES
    for table in tables:
        user_id = next(c for c in inspect(engine).get_columns(table) if c["name"] == "user_id")
        assert user_id["nullable"] is False, table


def test_without_an_argument_the_database_is_in_APPLAI_DATA_DIR(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, open_db: Opener
):
    monkeypatch.setenv("APPLAI_DATA_DIR", str(tmp_path))

    open_db()

    assert _revision(tmp_path / "applai.db") == _head()


@pytest.mark.parametrize("value", [None, ""], ids=["unset", "empty"])
def test_without_APPLAI_DATA_DIR_the_error_names_it(
    monkeypatch: pytest.MonkeyPatch, value: str | None
):
    if value is None:
        monkeypatch.delenv("APPLAI_DATA_DIR", raising=False)
    else:
        monkeypatch.setenv("APPLAI_DATA_DIR", value)

    with pytest.raises(DatabaseError, match="APPLAI_DATA_DIR"):
        open_database()


def test_a_database_behind_head_is_copied_before_it_is_upgraded(tmp_path: Path, open_db: Opener):
    with open_db(tmp_path).begin() as connection:
        command.downgrade(alembic_config(connection), "-1")
    behind = _revision(tmp_path / "applai.db")
    assert behind != _head()
    # Something only this database holds, to recognize its copy.
    with closing(sqlite3.connect(tmp_path / "applai.db")) as connection, connection:
        connection.execute("CREATE TABLE notes (text TEXT)")
        connection.execute("INSERT INTO notes VALUES ('written before the upgrade')")

    open_db(tmp_path)

    backup = tmp_path / f"applai.db.bak-{behind or 'base'}"
    assert _backups(tmp_path) == [backup.name]
    assert _revision(backup) == behind
    assert _notes(backup) == ["written before the upgrade"]
    assert _revision(tmp_path / "applai.db") == _head()


def test_an_up_to_date_database_is_not_copied(tmp_path: Path, open_db: Opener):
    open_db(tmp_path)

    open_db(tmp_path)

    assert _backups(tmp_path) == []


def test_a_migration_that_fails_leaves_the_database_as_it_was(tmp_path: Path, open_db: Opener):
    # A table the first migration creates last already exists: the migration fails on it.
    with closing(sqlite3.connect(tmp_path / "applai.db")) as connection:
        connection.execute("CREATE TABLE state_changes (id INTEGER PRIMARY KEY)")

    with pytest.raises(OperationalError):
        open_db(tmp_path)

    with closing(sqlite3.connect(tmp_path / "applai.db")) as connection:
        names = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        assert [name for (name,) in names] == ["state_changes"]


def test_an_offer_url_is_unique_per_user_id(tmp_path: Path, open_db: Opener):
    engine = open_db(tmp_path)
    with Session(engine) as session:
        session.add(_offer(user_id=1))
        session.commit()

        session.add(_offer(user_id=1))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        session.add(_offer(user_id=2))
        session.commit()
        users = session.scalars(select(Offer.user_id).where(Offer.url == OFFER_URL))
        assert sorted(users) == [1, 2]


def test_an_offer_has_at_most_one_application(tmp_path: Path, open_db: Opener):
    engine = open_db(tmp_path)
    with Session(engine) as session:
        offer = _offer()
        session.add(offer)
        session.flush()
        assert offer.state == "new"
        session.add(Application(user_id=1, offer_id=offer.id, state="drafting"))
        session.commit()

        session.add(Application(user_id=1, offer_id=offer.id, state="drafting"))
        with pytest.raises(IntegrityError):
            session.commit()


def test_every_connection_enforces_foreign_keys_uses_wal_and_waits_when_busy(
    tmp_path: Path, open_db: Opener
):
    engine = open_db(tmp_path)

    with ExitStack() as stack:
        # Connections open side by side are distinct connections from the pool.
        connections = [stack.enter_context(engine.connect()) for _ in range(3)]
        for connection in connections:
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
            assert connection.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
            busy_timeout = connection.exec_driver_sql("PRAGMA busy_timeout").scalar()
            assert busy_timeout == BUSY_TIMEOUT_MS > 0

    with Session(engine) as session:
        session.add(Application(user_id=1, offer_id=404, state="drafting"))
        with pytest.raises(IntegrityError):
            session.commit()


def test_an_offer_older_than_the_notion_sync_is_one_applai_found(tmp_path: Path, open_db: Opener):
    with open_db(tmp_path).begin() as connection:
        command.downgrade(alembic_config(connection), "0001")
        connection.exec_driver_sql(
            "INSERT INTO offers (user_id, url, title, company, created_at, updated_at)"
            f" VALUES (1, '{OFFER_URL}', 'Data engineer', 'Brindille Logistique',"
            " '2026-11-19 09:00:00', '2026-11-19 09:00:00')"
        )

    with Session(open_db(tmp_path)) as session:
        offer = session.scalars(select(Offer)).one()
        assert (offer.url, offer.origin, offer.notion_status) == (OFFER_URL, "applai", None)


def test_models_and_migrations_agree(tmp_path: Path, open_db: Opener):
    with open_db(tmp_path).connect() as connection:
        context = MigrationContext.configure(
            connection, opts={"compare_type": True, "compare_server_default": True}
        )
        assert compare_metadata(context, Base.metadata) == []


def test_the_agent_runs_migration_only_adds_its_table(tmp_path: Path, open_db: Opener):
    with open_db(tmp_path).begin() as connection:
        command.downgrade(alembic_config(connection), "0001")
    with closing(sqlite3.connect(tmp_path / "applai.db")) as connection, connection:
        connection.execute(
            "INSERT INTO offers (user_id, url, title, company, state, created_at, updated_at)"
            " VALUES (1, ?, 'Data engineer', 'Brindille Logistique', 'new', '2026-11-19', ?)",
            (OFFER_URL, "2026-11-19"),
        )
        before = {name for (name,) in connection.execute("SELECT name FROM sqlite_master")}
    assert "agent_runs" not in before

    engine = open_db(tmp_path)

    assert _revision(tmp_path / "applai.db") == _head()
    after = set(inspect(engine).get_table_names())
    assert {"agent_runs"} <= after
    assert after - {"agent_runs", "triages", *LATER_TABLES} <= before
    with Session(engine) as session:
        assert session.scalars(select(Offer.url)).all() == [OFFER_URL]


def test_the_triages_migration_keeps_every_offer_with_no_description(
    tmp_path: Path, open_db: Opener
):
    with open_db(tmp_path).begin() as connection:
        command.downgrade(alembic_config(connection), "0002")
    with closing(sqlite3.connect(tmp_path / "applai.db")) as connection, connection:
        connection.execute(
            "INSERT INTO offers (user_id, url, title, company, state, created_at, updated_at)"
            " VALUES (1, ?, 'Data engineer', 'Brindille Logistique', 'described', ?, ?)",
            (OFFER_URL, "2026-11-19", "2026-11-19"),
        )
        before = {name for (name,) in connection.execute("SELECT name FROM sqlite_master")}
    assert "triages" not in before

    engine = open_db(tmp_path)

    after = set(inspect(engine).get_table_names())
    assert after - {"triages", *LATER_TABLES} <= before
    with Session(engine) as session:
        offer = session.scalars(select(Offer)).one()
        assert (offer.url, offer.state, offer.description) == (OFFER_URL, "described", None)


def test_the_answer_labels_migration_keeps_every_offer_label(tmp_path: Path, open_db: Opener):
    with open_db(tmp_path).begin() as connection:
        command.downgrade(alembic_config(connection), "0017")
    with closing(sqlite3.connect(tmp_path / "applai.db")) as connection, connection:
        connection.execute(
            "INSERT INTO offers (id, user_id, url, title, company, state, created_at, updated_at)"
            " VALUES (7, 1, ?, 'Data engineer', 'Brindille Logistique', 'declined', ?, ?)",
            (OFFER_URL, "2026-11-19", "2026-11-19"),
        )
        connection.execute(
            "INSERT INTO labels (id, user_id, offer_id, level, decision, reasons, note,"
            " correction, created_at) VALUES (3, 1, 7, 'offer', 'not_interested',"
            " '[\"salary\"]', 'Trop loin.', 1, '2026-11-19')"
        )

    engine = open_db(tmp_path)

    with Session(engine) as session:
        label = session.scalars(select(Label)).one()
    assert (label.id, label.offer_id, label.decision, label.reasons, label.note) == (
        3, 7, "not_interested", ["salary"], "Trop loin.",
    )  # fmt: skip
    assert (label.correction, label.application_id, label.diff) == (True, None, None)


def test_answer_labels_from_before_the_rejected_text_keep_working_and_show_in_the_trace(
    tmp_path: Path, open_db: Opener
):
    engine = open_db(tmp_path)
    with Session(engine) as session, session.begin():
        offer = _offer()
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state="answers_checked")
        session.add(application)
        session.flush()
        session.add(StateChange(user_id=1, offer_id=offer.id, application_id=application.id,
                                from_state="drafted", to_state="answers_checked",
                                actor="candidate", changed_at=datetime(2026, 11, 20)))  # fmt: skip
        offer_id, application_id = offer.id, application.id
    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0026")
    engine.dispose()
    with closing(sqlite3.connect(tmp_path / "applai.db")) as connection, connection:
        connection.execute(
            "INSERT INTO labels (id, user_id, offer_id, application_id, level, decision, reasons,"
            " note, correction, created_at) VALUES (4, 1, ?, ?, 'answers', 'rejected', '[]',"
            " 'Trop vague.', 1, '2026-11-19')",
            (offer_id, application_id),
        )

    engine = open_db(tmp_path)

    with Session(engine) as session:
        label = session.scalars(select(Label)).one()
    assert (label.id, label.note, label.answer_id, label.rejected_text) == (
        4, "Trop vague.", None, None,
    )  # fmt: skip
    [gate] = [s for s in application_trace(engine, 1, application_id).steps if s.kind == "gate"]
    old = {"answer_id": None, "reason": "Trop vague.", "text": None}
    assert gate.model_dump(include={"corrections", "rejections"}) == {
        "corrections": 1, "rejections": [old],
    }  # fmt: skip


def test_draft_answer_nullable_agent_run_migration_keeps_answer_labels(
    tmp_path: Path, open_db: Opener
):
    from applai.models import DraftAnswer

    engine = open_db(tmp_path)
    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0030")
    engine.dispose()
    with closing(sqlite3.connect(tmp_path / "applai.db")) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "INSERT INTO offers (id, user_id, url, title, company, state, created_at, updated_at)"
            " VALUES (1, 1, ?, 'Data engineer', 'Brindille', 'accepted', ?, ?)",
            (OFFER_URL, "2026-11-19", "2026-11-19"),
        )
        conn.execute(
            "INSERT INTO applications (id, user_id, offer_id, state, created_at, updated_at)"
            " VALUES (1, 1, 1, 'drafted', '2026-11-19', '2026-11-19')"
        )
        conn.execute(
            "INSERT INTO agent_runs (id, user_id, offer_id, application_id, agent, model,"
            " started_at, duration_ms, outcome) VALUES (1, 1, 1, 1, 'drafting', 'opus',"
            " '2026-11-19', 100, 'ok')"
        )
        conn.execute(
            "INSERT INTO draft_answers (id, user_id, application_id, agent_run_id, kind,"
            " field_index, label, sentences, text, status, created_at) VALUES"
            " (1, 1, 1, 1, 'question', 0, 'Q ?', '[]', 'Texte.', 'accepted', '2026-11-19')"
        )
        conn.execute(
            "INSERT INTO labels (id, user_id, offer_id, application_id, level, decision, reasons,"
            " correction, answer_id, created_at) VALUES"
            " (1, 1, 1, 1, 'answers', 'accepted', '[]', 0, 1, '2026-11-19')"
        )
    engine = open_db(tmp_path)
    with Session(engine) as session, session.begin():
        assert session.scalars(select(Label)).one().answer_id == 1
        row = DraftAnswer(user_id=1, application_id=1, agent_run_id=None, kind="question",
                          field_index=1, label="Suite ?", sentences=[], text="Autre.")  # fmt: skip
        session.add(row)
        session.flush()
        assert row.agent_run_id is None


def test_agent_run_effort_migration_keeps_existing_runs_and_downgrades_cleanly(
    tmp_path: Path, open_db: Opener
):
    from applai.models import AgentRun, DraftAnswer

    engine = open_db(tmp_path)
    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0031")
    engine.dispose()
    with closing(sqlite3.connect(tmp_path / "applai.db")) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "INSERT INTO offers (id, user_id, url, title, company, state, created_at, updated_at)"
            " VALUES (1, 1, ?, 'Data engineer', 'Brindille', 'accepted', ?, ?)",
            (OFFER_URL, "2026-11-19", "2026-11-19"),
        )
        conn.execute(
            "INSERT INTO applications (id, user_id, offer_id, state, created_at, updated_at)"
            " VALUES (1, 1, 1, 'drafted', '2026-11-19', '2026-11-19')"
        )
        conn.execute(
            "INSERT INTO agent_runs (id, user_id, offer_id, application_id, agent, model,"
            " started_at, duration_ms, outcome) VALUES (1, 1, 1, 1, 'drafting', 'claude-opus-5-5',"
            " '2026-11-19', 100, 'ok')"
        )
        conn.execute(
            "INSERT INTO draft_answers (id, user_id, application_id, agent_run_id, kind,"
            " field_index, label, sentences, text, status, created_at) VALUES"
            " (1, 1, 1, 1, 'question', 0, 'Q ?', '[]', 'Texte.', 'accepted', '2026-11-19')"
        )

    engine = open_db(tmp_path)
    with Session(engine) as session, session.begin():
        old = session.get_one(AgentRun, 1)
        assert old.effort is None
        session.add(AgentRun(
            user_id=1, offer_id=1, application_id=1, agent="drafting", model="claude-opus-5-5",
            effort="high", started_at=datetime(2026, 11, 20), duration_ms=200, outcome="ok",
        ))  # fmt: skip
    with Session(engine) as session:
        assert [r.effort for r in session.scalars(select(AgentRun).order_by(AgentRun.id))] == [
            None, "high",
        ]  # fmt: skip
        assert session.get_one(DraftAnswer, 1).agent_run_id == 1

    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0031")
    with closing(sqlite3.connect(tmp_path / "applai.db")) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(agent_runs)")]
        assert "effort" not in columns
        assert conn.execute("SELECT COUNT(*) FROM agent_runs").fetchone()[0] == 2
        run_id = conn.execute("SELECT agent_run_id FROM draft_answers WHERE id = 1").fetchone()[0]
        assert run_id == 1


def test_general_writing_rules_migration_keeps_rules_from_remarks_and_downgrades(
    tmp_path: Path, open_db: Opener
):
    from applai.models import WritingRule

    engine = open_db(tmp_path)
    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0032")
    engine.dispose()
    with closing(sqlite3.connect(tmp_path / "applai.db")) as conn, conn:
        conn.execute(
            "INSERT INTO offers (id, user_id, url, title, company, state, created_at, updated_at)"
            " VALUES (1, 1, ?, 'Data engineer', 'Brindille', 'accepted', ?, ?)",
            (OFFER_URL, "2026-11-19", "2026-11-19"),
        )
        conn.execute(
            "INSERT INTO applications (id, user_id, offer_id, state, created_at, updated_at)"
            " VALUES (1, 1, 1, 'drafted', '2026-11-19', '2026-11-19')"
        )
        conn.execute(
            "INSERT INTO writing_rules (id, user_id, application_id, passage, text, created_at)"
            " VALUES (1, 1, 1, 'six ans', 'donne des exemples', '2026-11-20 09:00:00')"
        )

    engine = open_db(tmp_path)
    with Session(engine) as session, session.begin():
        old = session.get_one(WritingRule, 1)
        assert (old.application_id, old.passage, old.text, old.created_at) == (
            1, "six ans", "donne des exemples", datetime(2026, 11, 20, 9),
        )  # fmt: skip
        session.add(WritingRule(user_id=1, application_id=None, passage="", text="Cordialement."))

    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0032")
    with closing(sqlite3.connect(tmp_path / "applai.db")) as conn:
        rows = conn.execute("SELECT id, application_id, passage, text FROM writing_rules")
        assert rows.fetchall() == [(1, 1, "six ans", "donne des exemples")]
        notnull = {row[1]: row[3] for row in conn.execute("PRAGMA table_info(writing_rules)")}
        assert notnull["application_id"] == 1


def test_the_refusal_seen_migration_marks_every_refusal_already_recorded_as_seen(
    tmp_path: Path, open_db: Opener
):
    from fastapi.testclient import TestClient

    from applai.app import create_app

    engine = open_db(tmp_path)
    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0062")
    engine.dispose()
    with closing(sqlite3.connect(tmp_path / "applai.db")) as conn, conn:
        for id, state, quote in [
            (1, "refused", "sûre"),
            (2, "sent", "probable"),
            (3, "sent", None),
        ]:
            conn.execute(
                "INSERT INTO offers (id, user_id, url, title, company, state, created_at,"
                " updated_at) VALUES (?, 1, ?, 'Data engineer', 'Brindille', 'accepted', ?, ?)",
                (id, f"{OFFER_URL}-{id}", "2026-11-19", "2026-11-19"),
            )
            conn.execute(
                "INSERT INTO applications (id, user_id, offer_id, state, refusal_quote,"
                " refusal_received_at, created_at, updated_at)"
                " VALUES (?, 1, ?, ?, ?, '2026-12-01 09:00:00', '2026-11-19', '2026-11-19')",
                (id, id, state, quote),
            )

    open_db(tmp_path)

    with closing(sqlite3.connect(tmp_path / "applai.db")) as conn:
        seen = conn.execute("SELECT id, refusal_seen_at IS NOT NULL FROM applications").fetchall()
        assert seen == [(1, 1), (2, 1), (3, 0)]
    app = create_app(tmp_path, frontend_dir=tmp_path / "none")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/replies").json() == []


def test_the_account_search_migration_keeps_the_reads_and_searches_and_downgrades(
    tmp_path: Path, open_db: Opener
):
    from applai import models

    noon = datetime(2026, 11, 20, 12)
    engine = open_db(tmp_path)
    with Session(engine) as session, session.begin():
        offer = _offer()
        refused = models.LinkedInSearch(user_id=1, query="AI", asked_at=noon)
        session.add_all([offer, refused])
        session.flush()
        session.add(models.LinkedInRead(user_id=1, offer_id=offer.id, read_at=noon))
        session.add(models.LinkedInRead(user_id=1, read_at=noon))  # a search's
    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0076")
    engine.dispose()
    with closing(sqlite3.connect(tmp_path / "applai.db")) as conn:
        assert conn.execute("SELECT id, offer_id FROM linkedin_reads").fetchall() == [(1, 1)]
        notnull = {row[1]: row[3] for row in conn.execute("PRAGMA table_info(linkedin_reads)")}
        assert notnull["offer_id"] == 1

    with Session(open_db(tmp_path)) as session:
        read = session.scalars(select(models.LinkedInRead)).one()
        assert (read.offer_id, read.read_at) == (1, noon)
        search = session.scalars(select(models.LinkedInSearch)).one()
        assert (search.asked_at, search.account_error) == (noon, None)


def test_contract_type_migration_backfills_existing_offers_tracks_changes_and_downgrades(
    tmp_path: Path, open_db: Opener
):
    engine = open_db(tmp_path)
    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0092")
    engine.dispose()
    with closing(sqlite3.connect(tmp_path / "applai.db")) as conn, conn:
        conn.execute(
            "INSERT INTO offers (id, user_id, url, title, company, contract, description,"
            " state, created_at, updated_at) VALUES"
            " (1, 1, ?, 'Data engineer - Stage', 'Brindille', NULL, NULL, 'new', ?, ?),"
            " (2, 1, ?, 'Analyste', 'Pivoine', NULL, 'Poste en CDI à Paris.', 'described', ?, ?)",
            (
                OFFER_URL,
                "2026-11-19",
                "2026-11-19",
                f"{OFFER_URL}-2",
                "2026-11-19",
                "2026-11-19",
            ),
        )

    engine = open_db(tmp_path)
    with Session(engine) as session, session.begin():
        first, second = session.get_one(Offer, 1), session.get_one(Offer, 2)
        assert (first.contract_type, second.contract_type) == ("internship", "permanent")
        second.title = "Analyste - Alternance"
        session.add(
            Offer(
                user_id=1,
                url=f"{OFFER_URL}-3",
                title="Ingénieur ML",
                company="Norvane",
                contract="CDD",
            )
        )
    with Session(engine) as session:
        assert session.get_one(Offer, 2).contract_type == "apprenticeship"
        added = session.scalars(select(Offer).where(Offer.url == f"{OFFER_URL}-3")).one()
        assert added.contract_type == "fixed_term"

    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0092")
    with closing(sqlite3.connect(tmp_path / "applai.db")) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(offers)")]
        assert "contract_type" not in columns


def _check_head_file(migrations: Path) -> None:
    # Two PRs that take the same number write different names here, so Git shows the second
    # one in conflict instead of letting both merge into two heads.
    written = (migrations / "HEAD").read_text().strip()
    last = ScriptDirectory(str(migrations)).get_revision("head")
    assert last is not None
    name = Path(last.path).stem
    assert written == name, f"Write {name} in src/applai/migrations/HEAD"


def test_migrations_head_names_the_last_migration():
    _check_head_file(Path(__file__).parents[1] / "src/applai/migrations")


def _add_migration(migrations: Path, name: str, down: str | None, written: str) -> None:
    (migrations / "versions").mkdir(parents=True, exist_ok=True)
    number = name.split("_")[0]
    script = f"revision = {number!r}\ndown_revision = {down!r}\n"
    (migrations / "versions" / f"{name}.py").write_text(script)
    (migrations / "HEAD").write_text(written + "\n")


def test_head_holding_only_the_number_of_the_last_migration_fails(tmp_path: Path):
    _add_migration(tmp_path, "0001_offers", None, "0001")
    with pytest.raises(AssertionError, match="Write 0001_offers in"):
        _check_head_file(tmp_path)


def test_head_holding_the_file_name_of_the_last_migration_passes(tmp_path: Path):
    _add_migration(tmp_path, "0001_offers", None, "0001_offers")
    _check_head_file(tmp_path)


def test_two_branches_that_take_the_same_number_conflict_on_head(tmp_path: Path):
    migrations = tmp_path / "migrations"

    def commit(name: str, down: str | None) -> None:
        _add_migration(migrations, name, down, name)
        _check_head_file(migrations)
        git(tmp_path, "add", ".")
        git(tmp_path, "commit", "-qm", name)

    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.name", "Camille Exemple")
    git(tmp_path, "config", "user.email", "camille@example.org")
    (tmp_path / ".gitignore").write_text("__pycache__/\n")
    commit("0001_offers", None)
    git(tmp_path, "checkout", "-qb", "interviews")
    commit("0002_interviews", "0001")
    git(tmp_path, "checkout", "-qb", "exchanges", "main")
    commit("0002_exchanges", "0001")

    with pytest.raises(subprocess.CalledProcessError):
        git(tmp_path, "merge", "-q", "interviews")

    assert git(tmp_path, "diff", "--name-only", "--diff-filter=U") == "migrations/HEAD"
