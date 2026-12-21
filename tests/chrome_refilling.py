"""An application filled in Chrome and filled again (« Réessayer »): its first fill, and the
agent's new tab locked through the app's routes."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chrome_filling import FILLED, TAB, open_its_tab, take_screenshots
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_form_reader import (  # type: ignore[import-not-found]
    CV,
    EXTENSION,
    NAME,
    _application,  # pyright: ignore[reportPrivateUsage]
)

OLD_TAB = 77  # the tab the first run filled

OLD_PNG = b"\x89PNG\r\n\x1a\nold"
PLAN = [{"field": 0, "label": "Nom complet", "kind": "fill", "value": "Jeanne Dupont"},
        {"field": 1, "label": "CV", "kind": "attach", "value": "cv"}]  # fmt: skip
REFUSED = [FILLED[0], {"field": 1, "value": None, "file": None, "unfilled": "refused"}]
CV_EMPTY = [{"severity": "blocking", "field": "CV", "message": "required_empty"}]


def filled_in_chrome(engine: Engine, data_dir: Path, state: str, read: bool = True) -> int:
    """Jeanne Dupont's application to « Brightlake », filled in Chrome with the CV field unfilled
    and reviewed, then in state, fast apply on; validated, its send authorized and its lock
    lifted, else its first tab locked. read: its form read in Chrome, else by the extension."""
    now = datetime.now(UTC).replace(tzinfo=None)
    validated = state == "validated"
    application_id = _application(
        engine, state=state, form_fields=[NAME, CV], read_in_chrome_at=now if read else None,
        fill_plan=PLAN,
        filled_fields=REFUSED, review_problems=CV_EMPTY, fast_apply_at=now,
        send_authorized_at=now if validated else None, lock_tab=None if validated else OLD_TAB,
        lock_set_at=None if validated else now)  # fmt: skip
    stored = data_dir / "applications" / str(application_id)
    stored.mkdir(parents=True)
    (stored / "filled.png").write_bytes(OLD_PNG)
    return application_id


class Relocking:
    """The agent opens a new tab; through applAI's routes the hook posts it and the extension
    reports it locked, but not in the first unlocked runs; the agent asks whether it may act
    there, then takes its screenshots."""

    def __init__(self, application_id: int, unlocked: int = 0) -> None:
        self.application_id, self.unlocked = application_id, unlocked
        self.client: TestClient | None = None
        self.posted: list[int] = []
        self.status: list[dict[str, Any]] = []

    def __call__(self, settings: Path) -> None:
        assert self.client is not None
        locks = f"/api/browser/locks/{self.application_id}"
        open_its_tab(settings)
        self.posted.append(self.client.post(locks, json={"tab_id": TAB}).status_code)
        self.unlocked -= 1
        if self.unlocked < 0:
            self.posted.append(self.client.post(f"{locks}/set", json={"tab_id": TAB},
                                                headers=EXTENSION).status_code)  # fmt: skip
        self.status.append(self.client.get(locks).json())
        take_screenshots(settings)


def fill_again(client: TestClient, application_id: int) -> int:
    """« Réessayer » on the final validation screen."""
    return client.post(f"/api/applications/{application_id}/fill-again").status_code
