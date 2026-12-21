"""What the tests of correcting a CV's changes share: two changes, the routes that decide them."""

from typing import Any

from cv_tailoring import BULLETS, FORECAST, cv_change
from fastapi.testclient import TestClient

REWORD = cv_change("reword", f"{BULLETS}[2]", text=FORECAST, facts=("F3",))
REORDER = cv_change("reorder", BULLETS, order=[2, 0, 1])


def application_url(application_id: int, tail: str = "") -> str:
    return f"/api/applications/{application_id}{tail}"


def decide_change(client: TestClient, application_id: int, change: int, **body: Any) -> Any:
    return client.post(application_url(application_id, f"/cv/changes/{change}"), json=body)


def served_cv(client: TestClient, application_id: int) -> bytes:
    return client.get(f"/api/applications/{application_id}/files/cv").content
