"""A job page, its posting and the extension's headers, and a copilot over them."""

import json
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient

EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"


EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}


NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


URL = "https://jobs.lever.co/pivoine-analytics/4f2a-data-engineer"  # its own form


POSTING: dict[str, Any] = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Data engineer",
    "description": "<p>Pivoine Analytics aide les bibliothèques à prêter mieux.</p>",
    "hiringOrganization": {"@type": "Organization", "name": "Pivoine Analytics"},
}


PAGE = (
    f'<html><head><script type="application/ld+json">{json.dumps(POSTING)}</script></head>'
    "<body><main><p>Pivoine Analytics aide les bibliothèques à prêter mieux.</p></main></body>"
    "</html>"
)


NO_COMPANY = "<html><head><title>Data engineer</title></head><body><p>Missions</p></body></html>"


def copilot(client: TestClient, url: str = URL, html: str = PAGE, **choices: Any) -> Any:
    body = {"url": url, "html": html, "tab_id": 812, "language": "fr", "photo": "auto"} | choices
    return client.post("/api/browser/copilot", json=body, headers=EXTENSION)
