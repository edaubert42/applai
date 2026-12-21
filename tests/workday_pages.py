"""What the Workday code-fill tests share (ADR 0019): the job's URLs, and the helpers that start
copilot on it, post a page of its form and read the answer."""

from typing import Any

from chrome_reading import EXTENSION
from code_filling import PAGE, TAB
from fastapi.testclient import TestClient

JOB = "https://northwind.wd3.myworkdayjobs.com/fr-FR/Careers/job/Paris/Data-Engineer_R100"
APPLY = f"{JOB}/apply/applyManually"


def start_workday(client: TestClient) -> int:
    body = {"url": JOB, "html": PAGE, "tab_id": TAB, "language": "fr", "photo": "auto"}
    body |= {"code_fill": True}
    started = client.post("/api/browser/copilot", json=body, headers=EXTENSION)
    assert started.status_code == 202, started.text
    return started.json()["application_id"]


def post_workday_page(
    client: TestClient, aid: int, fields: list[dict[str, Any]], send: bool = False
) -> Any:
    body = {"tab_id": TAB, "url": APPLY, "fields": fields, "send": send, "google_sign_in": False}
    return client.post(f"/api/browser/code-fills/{aid}", json=body, headers=EXTENSION)


def workday_answer(posted: Any) -> str:
    assert posted.status_code == 200, posted.text
    return posted.json()["answer"]
