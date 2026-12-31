"""The candidate's database, applai.db in the data directory, kept at the head migration.

open_database() applies pending migrations in one transaction, so a migration that fails
leaves the database as it was. Before changing a database that holds anything, it copies
it to applai.db.bak-<its revision>, or bak-base if it has none. It also keeps a recent copy
outside the data directory (backup.py), and refuses to open without a place for it.

A new migration goes in migrations/versions, after the last one. tests/test_database.py
fails until the models and the migrations describe the same tables. Foreign keys stay on
while migrating, so a migration that rebuilds a table others reference must allow for it.
"""

import os
import sqlite3
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event, inspect
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from applai.backup import BackupError, back_up_if_due, backup_directory
from applai.profile import DATA_DIR_VARIABLE

DATABASE_FILE = "applai.db"
BUSY_TIMEOUT_MS = 10_000  # how long a connection waits for another one to finish writing
_PRAGMAS = (
    f"busy_timeout = {BUSY_TIMEOUT_MS}",
    "foreign_keys = ON",
    "journal_mode = WAL",
    "synchronous = NORMAL",
    "temp_store = MEMORY",
)


class DatabaseError(Exception):
    """A database applAI cannot open."""


def database_path(data_dir: Path | str | None = None) -> Path:
    """The database file in data_dir, by default the directory APPLAI_DATA_DIR names."""
    if data_dir is None:
        data_dir = os.environ.get(DATA_DIR_VARIABLE) or _no_data_dir()
    return Path(data_dir) / DATABASE_FILE


def open_database(
    data_dir: Path | str | None = None, backup_dir: Path | str | None = None
) -> Engine:
    """Open the database in data_dir, by default the directory APPLAI_DATA_DIR names.

    The copies go to backup_dir, by default the directory APPLAI_BACKUP_DIR names.
    """
    path = database_path(data_dir)
    try:
        backups = backup_directory(path.parent, backup_dir)
    except BackupError as error:
        raise DatabaseError(str(error)) from None
    engine = create_engine(URL.create("sqlite", database=str(path)))
    event.listen(engine, "connect", _configure)
    try:
        _upgrade(engine, path)
        back_up_if_due(path, backups)
    except BaseException:
        engine.dispose()
        raise
    return engine


def hold_write_lock(session: Session) -> None:
    """Take the database's write lock as the session's transaction begins, before it reads: what
    it reads then holds until it commits, another connection's write waiting (BUSY_TIMEOUT_MS).
    sqlite3 begins a transaction only at the first write, so a read before it may be stale."""
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")


def _no_data_dir() -> str:
    raise DatabaseError(
        f"{DATA_DIR_VARIABLE} is not set: set it to the candidate's data directory,"
        " or pass that directory to open_database()."
    )


def _configure(dbapi_connection: sqlite3.Connection, _: object) -> None:
    for pragma in _PRAGMAS:
        dbapi_connection.execute(f"PRAGMA {pragma}")


@lru_cache(maxsize=1)
def _head_revision() -> str | None:
    """The head migration revision, read once per process."""
    config = Config()
    config.set_main_option("script_location", "applai:migrations")
    return ScriptDirectory.from_config(config).get_current_head()


def _upgrade(engine: Engine, path: Path) -> None:
    head = _head_revision()
    with engine.begin() as connection:
        # sqlite3 would run each CREATE or ALTER on its own. IMMEDIATE also makes a second
        # applAI opening the database at the same time wait, then find it up to date.
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        revision = MigrationContext.configure(connection).get_current_revision()
        if revision == head:
            return
        if inspect(connection).get_table_names():
            _copy(path, path.with_name(f"{path.name}.bak-{revision or 'base'}"))
        config = Config()
        config.set_main_option("script_location", "applai:migrations")
        config.attributes["connection"] = connection
        command.upgrade(config, "head")


def _copy(path: Path, backup: Path) -> None:
    # SQLite's backup, not a file copy: it includes what is still in the write-ahead log.
    with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(backup)) as target:
        source.backup(target)
