import fcntl
import os
import shutil
import socket
import sqlite3
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
from typing import Any

import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from helpers import EXTENSION_ID, git
from sqlalchemy import Engine
from sqlalchemy.orm import Session

import applai.database as _database
from applai.app import create_app
from applai.models import Scan
from applai.watch.scan import Clock, local_now

# Heaviest test files run first so xdist workers never finish with an idle tail.
_SLOW_FIRST = (
    "test_screenshot.py",
    "test_railway.py",
    "test_serve.py",
    "test_secret_scan.py",
    "test_demo.py",
    "test_demo_app.py",
    "test_demo_history.py",
    "test_supervisor.py",
    "test_database.py",
    "test_backup.py",
    "test_cv.py",
)
_SLOW_RANK = {name: rank for rank, name in enumerate(_SLOW_FIRST)}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Order slowest test files first for optimal parallel scheduling across xdist workers."""
    items.sort(key=lambda item: _SLOW_RANK.get(item.path.name, len(_SLOW_RANK)))


def shared_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A directory shared by every xdist worker of this pytest run."""
    base = tmp_path_factory.getbasetemp()
    root = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "_shared"
    root.mkdir(parents=True, exist_ok=True)
    return root


def build_once(
    tmp_path_factory: pytest.TempPathFactory, name: str, build: Callable[[Path], None]
) -> Path:
    """Build `<shared>/<name>` atomically once across all xdist workers and return its path."""
    root = shared_dir(tmp_path_factory)
    target = root / name
    done = target / ".done"
    if done.exists():
        return target
    lock_path = root / f"{name}.lock"
    with lock_path.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not done.exists():
            staging = root / f".{name}.staging-{os.getpid()}"
            shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True)
            try:
                build(staging)
                (staging / ".done").write_text("ok")
                shutil.rmtree(target, ignore_errors=True)
                staging.replace(target)
            finally:
                shutil.rmtree(staging, ignore_errors=True)
    return target


@pytest.fixture(scope="session")
def migrated_database(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One real SQLite database migrated to head with Alembic once per pytest run.

    Copied into each test's own temporary directory instead of re-running every migration
    hundreds of times. tests/test_database.py bypasses this copy to test migrations directly.
    """

    def _build(staging: Path) -> None:
        data, backups = staging / "data", staging / "backups"
        data.mkdir()
        backups.mkdir()
        engine = _database.open_database(data, backups)
        engine.dispose()
        # Fold WAL into the single file so copying applai.db alone is complete.
        with closing(sqlite3.connect(data / _database.DATABASE_FILE)) as connection:
            connection.execute("PRAGMA journal_mode = DELETE")

    return build_once(tmp_path_factory, "migrated_db", _build) / "data" / _database.DATABASE_FILE


def refuse_network(patch: pytest.MonkeyPatch, allowed: Callable[[object], bool]) -> list[object]:
    """Refuses to resolve or connect to every host `allowed` rejects. Returns the addresses
    refused: each one stays there when the code under test catches the error."""
    refused: list[object] = []
    resolve = socket.getaddrinfo

    def resolve_allowed(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if not allowed(host):
            refused.append((host, port))
            raise socket.gaierror(socket.EAI_NONAME, "a test reaches no network")
        return resolve(host, port, *args, **kwargs)

    def guarded(real: Callable[..., Any]) -> Callable[..., Any]:
        def connect_allowed(out: socket.socket, address: Any) -> Any:
            if out.family in (socket.AF_INET, socket.AF_INET6) and not allowed(address[0]):
                refused.append(address)
                raise OSError("a test reaches no network")
            return real(out, address)

        return connect_allowed

    patch.setattr(socket, "getaddrinfo", resolve_allowed)
    for method in ("connect", "connect_ex"):
        patch.setattr(socket.socket, method, guarded(getattr(socket.socket, method)))
    return refused


def _this_machine(host: object) -> bool:
    name = host.decode() if isinstance(host, bytes) else host
    if name is None or name == "localhost":
        return True
    try:
        return ip_address(str(name)).is_loopback
    except ValueError:  # a name to look up
        return False


@pytest.fixture(autouse=True)
def no_network() -> Iterator[None]:
    """Fails a test that reaches past this machine and names where, even when the code under test
    caught the refusal. A process the test starts (Chromium, `applai serve`) is not guarded."""
    # Not the test's monkeypatch: its undo() must leave the guard in place.
    with pytest.MonkeyPatch.context() as patch:
        refused = refuse_network(patch, _this_machine)
        yield
    if refused:
        pytest.fail(f"the test reached the network: {refused}")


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
    # Before monkeypatch: torn down after it, so a test's patch over the guard's never outlives it.
    no_network: None,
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


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """The candidate's data directory: a file that needs more overrides this fixture."""
    return tmp_path


@pytest.fixture
def profiled_dir(tmp_path: Path) -> Path:
    """A data directory with the fictional candidate's profile, without CV sources."""
    write_profile_without_cv_sources(tmp_path)
    return tmp_path


@pytest.fixture
def candidate_dir(profiled_dir: Path) -> Path:
    """The same, with the settings that name the browser extension."""
    (profiled_dir / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    return profiled_dir


@pytest.fixture
def profile_with_cv(profiled_dir: Path) -> None:
    """The fictional candidate's profile, with a CV to attach."""
    with (profiled_dir / "profile.yaml").open("a") as written:
        written.write("cv: cv.pdf\n")
    (profiled_dir / "cv.pdf").write_bytes(b"%PDF-1.4 the fictional candidate's CV")


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    """The real database of the data directory, migrated."""
    engine = _database.open_database(data_dir)
    yield engine
    engine.dispose()


@pytest.fixture
def scanned_engine(tmp_path: Path) -> Iterator[Engine]:
    """The database of a data directory with the extension's settings and today's scan done."""
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    engine = _database.open_database(tmp_path)
    with Session(engine) as session, session.begin():
        now = datetime.now(UTC).replace(tzinfo=None)
        session.add(Scan(user_id=1, by_hand=False, started_at=now, finished_at=now, errors=[]))
    yield engine
    engine.dispose()


@pytest.fixture
def app_clock() -> Clock:
    """The clock the app under test reads: the real one unless a file overrides it."""
    return local_now


@pytest.fixture
def client(data_dir: Path, engine: Engine, app_clock: Clock) -> Iterator[TestClient]:
    """The real app on the data directory's database, started as applai serve starts it."""
    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend", clock=app_clock)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git repository with one commit on main and a branch `work` checked out."""
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "ada@example.org")
    git(tmp_path, "config", "user.name", "Ada Martin")
    (tmp_path / "README.md").write_text("applAI\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "start")
    git(tmp_path, "checkout", "-q", "-b", "work")
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def machine_in_paris() -> Iterator[None]:
    """The machine's time zone is the candidate's: Paris."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TZ", "Europe/Paris")
        time.tzset()
        yield
    time.tzset()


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
