"""The copy of extension/ that Chrome loads, kept up to date by applai serve."""

import os
import threading
from pathlib import Path

import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi import FastAPI
from fastapi.testclient import TestClient

from applai.cli import server
from applai.form.browser import shipped_extension_version
from applai.form.extension_copy import EXTENSION_DIR, copy_extension

SOURCE_FILES = sorted(p.relative_to(EXTENSION_DIR) for p in EXTENSION_DIR.rglob("*") if p.is_file())


@pytest.fixture
def chrome_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder Chrome loads, holding an old manifest, named by APPLAI_EXTENSION_DIR."""
    data, backups, folder = tmp_path / "data", tmp_path / "backups", tmp_path / "chrome"
    for directory in (data, backups, folder):
        directory.mkdir()
    write_profile_without_cv_sources(data)
    (folder / "manifest.json").write_text('{"version": "0.0.1"}')
    monkeypatch.setenv("APPLAI_DATA_DIR", str(data))
    monkeypatch.setenv("APPLAI_BACKUP_DIR", str(backups))
    monkeypatch.setenv("APPLAI_EXTENSION_DIR", str(folder))
    return folder


def _app() -> FastAPI:
    app = server(port=0).config.app
    assert isinstance(app, FastAPI)
    return app


def _extension_row(app: FastAPI) -> dict[str, object]:
    with TestClient(app, base_url="http://127.0.0.1") as client:
        sites = client.get("/api/services").json()["sites"]
    return next(row for row in sites if row["id"] == "extension")


def _held(folder: Path) -> list[Path]:
    return sorted(p.relative_to(folder) for p in folder.rglob("*") if p.is_file())


def test_serve_copies_every_file_of_the_extension_into_the_folder_chrome_loads(chrome_copy: Path):
    _app()

    assert _held(chrome_copy) == SOURCE_FILES
    for name in SOURCE_FILES:
        assert (chrome_copy / name).read_bytes() == (EXTENSION_DIR / name).read_bytes()


def test_serve_writes_nowhere_when_no_folder_is_named(
    chrome_copy: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("APPLAI_EXTENSION_DIR")

    app = _app()

    assert _held(chrome_copy) == [Path("manifest.json")]
    assert (chrome_copy / "manifest.json").read_text() == '{"version": "0.0.1"}'
    assert _extension_row(app)["last_error"] is None


def test_a_folder_that_is_missing_is_said_on_the_extension_row_and_a_restart_copies_it(
    chrome_copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    missing = tmp_path / "not-there"
    monkeypatch.setenv("APPLAI_EXTENSION_DIR", str(missing))

    app = _app()  # starts all the same

    error = _extension_row(app)["last_error"]
    assert isinstance(error, str) and str(missing) in error
    assert not missing.exists()

    missing.mkdir()  # the candidate fixes it, then starts again
    again = _app()
    assert _held(missing) == SOURCE_FILES
    assert _extension_row(again)["last_error"] is None


def test_a_folder_that_cannot_be_written_leaves_its_files_as_they_were(
    chrome_copy: Path, monkeypatch: pytest.MonkeyPatch
):
    chrome_copy.chmod(0o500)
    try:
        app = _app()
        error = _extension_row(app)["last_error"]
        assert isinstance(error, str) and str(chrome_copy) in error
        assert _held(chrome_copy) == [Path("manifest.json")]
        assert (chrome_copy / "manifest.json").read_text() == '{"version": "0.0.1"}'
    finally:
        chrome_copy.chmod(0o700)

    assert _extension_row(_app())["last_error"] is None  # fixed: a restart copies it
    assert _held(chrome_copy) == SOURCE_FILES


def test_a_file_the_copy_cannot_write_leaves_no_half_written_file_behind(chrome_copy: Path):
    (chrome_copy / "popup.html").mkdir()  # a folder where a file goes

    error = copy_extension(chrome_copy)

    assert error is not None
    assert not [p for p in chrome_copy.rglob("*.tmp")]
    # The manifest goes last: the old version stays until every file it ships is there.
    assert (chrome_copy / "manifest.json").read_text() == '{"version": "0.0.1"}'
    assert (chrome_copy / "lock.js").read_bytes() == (EXTENSION_DIR / "lock.js").read_bytes()


def test_two_copies_at_once_leave_every_file_whole(chrome_copy: Path):
    errors: list[str | None] = []
    start = threading.Barrier(2)

    def copy() -> None:
        start.wait()
        for _ in range(20):
            errors.append(copy_extension(chrome_copy))

    threads = [threading.Thread(target=copy) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == [None] * 40
    assert _held(chrome_copy) == SOURCE_FILES
    for name in SOURCE_FILES:
        assert (chrome_copy / name).read_bytes() == (EXTENSION_DIR / name).read_bytes()


def test_a_copy_never_shows_a_half_written_file(chrome_copy: Path):
    """A reader of the folder sees each file as it was or as it is, never between."""
    old = b"old " * 1_000_000
    target = chrome_copy / "background.js"
    (chrome_copy / "old").write_bytes(old)
    (chrome_copy / "old").replace(target)
    new = (EXTENSION_DIR / "background.js").read_bytes()
    stop, seen = threading.Event(), set[bytes]()

    def read() -> None:
        while not stop.is_set():
            seen.add(target.read_bytes())

    reader = threading.Thread(target=read)
    reader.start()
    try:
        for _ in range(30):
            assert copy_extension(chrome_copy) is None
            (chrome_copy / "old").write_bytes(old)
            (chrome_copy / "old").replace(target)  # the old file, back whole
    finally:
        stop.set()
        reader.join(timeout=10)

    assert seen <= {old, new}


def test_the_browser_pages_answer_holds_the_shipped_version(chrome_copy: Path):
    data = Path(os.environ["APPLAI_DATA_DIR"])
    (data / "settings.yaml").write_text("extension_id: kfbcmpgnoaljdhiekfbcmpgnoaljdhie\n")
    with TestClient(_app(), base_url="http://127.0.0.1") as client:
        response = client.get("/api/browser/pages")

    shipped = ".".join(map(str, shipped_extension_version()))
    assert response.status_code == 200
    assert response.headers["X-ApplAI-Shipped-Extension"] == shipped
