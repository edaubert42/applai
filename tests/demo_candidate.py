"""The fictional candidate's whole demo data directory, copied where a test can change it."""

import shutil
from pathlib import Path

import pytest
from demo_profile import DEMO_DIR


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the demo candidate's data directory, named by APPLAI_DATA_DIR."""
    directory = tmp_path / "data"
    shutil.copytree(DEMO_DIR, directory)
    monkeypatch.setenv("APPLAI_DATA_DIR", str(directory))
    return directory
