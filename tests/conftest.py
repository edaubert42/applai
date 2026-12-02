import shutil
import sqlite3
import subprocess
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine

import applai.database as _database


@pytest.fixture(scope="session")
def migrated_database(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One real SQLite database migrated to head with Alembic once per session/worker.

    Copied into each test's own temporary directory instead of re-running every migration
    hundreds of times. tests/test_database.py bypasses this copy to test migrations directly.
    """
    data = tmp_path_factory.mktemp("template_db_data")
    backups = tmp_path_factory.mktemp("template_db_backups")
    engine = _database.open_database(data, backups)
    engine.dispose()
    path = data / _database.DATABASE_FILE
    # Fold WAL into the single file so copying applai.db alone is complete.
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA journal_mode = DELETE")
    return path


@pytest.fixture(autouse=True)
def fast_database(
    request: pytest.FixtureRequest,
    migrated_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seed an empty test DB from the session's migrated copy; real migrations run otherwise."""
    if request.path.name == "test_database.py":
        return
    real_upgrade = _database._upgrade  # pyright: ignore[reportPrivateUsage]

    def _seeded_upgrade(engine: Engine, path: Path) -> None:
        if path.parent.is_dir() and (not path.exists() or path.stat().st_size == 0):
            shutil.copy2(migrated_database, path)
            # Trigger _configure (WAL, foreign_keys, busy_timeout) just as real _upgrade does.
            with engine.connect():
                pass
            return
        real_upgrade(engine, path)

    monkeypatch.setattr(_database, "_upgrade", _seeded_upgrade)


@pytest.fixture(autouse=True)
def no_real_services(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clears what names the candidate's real services and data: a test sets what it needs."""
    for var in (
        "APPLAI_LINKEDIN_MCP",
        "APPLAI_MS_CLIENT_ID",
        "APPLAI_NOTION_TOKEN",
        "APPLAI_DATA_DIR",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def backup_dir(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """A backup directory outside every test's data directory, named by APPLAI_BACKUP_DIR.

    Outside test_backup.py, pre-seeds a recent marker so open_database() skips writing a
    redundant backup zip and SQLite copy on every single test.
    """
    directory = tmp_path_factory.mktemp("backups")
    if request.path.name != "test_backup.py":
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        (directory / f"applai-{stamp}.db").write_bytes(b"")
    monkeypatch.setenv("APPLAI_BACKUP_DIR", str(directory))
    return directory


@pytest.fixture(scope="session")
def logged_in_claude() -> None:
    """Skips a test that runs a real agent when `claude` is not installed or not logged in."""
    if shutil.which("claude") is None:
        pytest.skip("claude is not installed")
    status = subprocess.run(
        ["claude", "auth", "status"], capture_output=True, stdin=subprocess.DEVNULL, check=False
    )
    if status.returncode != 0:
        pytest.skip("claude is not logged in")
