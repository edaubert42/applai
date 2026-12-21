"""A scan stopped by a wrong setting says which one (#1013): the real scan, a real settings.yaml,
a fake Microsoft, and the status the candidate reads (GET /api/scan)."""

from pathlib import Path

import httpx2
from fake_microsoft import (
    CLIENT_ID,
    FakeMicrosoft,
    alert_mail,
    signed_in_mailbox,
    stored_mail_reads,
    stored_offers,
)
from fake_microsoft import microsoft as microsoft  # fixture
from fastapi.testclient import TestClient
from scan_setup import scanner_of
from sqlalchemy import Engine

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.watch.scan import Watch

OLD_KEY = "settings.yaml: acknowledgment_folder is now called updates_folder"


def _scan_by_hand(client: TestClient) -> list[str]:
    assert client.post("/api/scan").status_code == 202
    scanner_of(client).wait()
    return client.get("/api/scan").json()["last_scan"]["errors"]


def _scans_with(data_dir: Path, microsoft: FakeMicrosoft, settings: str, then: str):
    """A scan with settings, then one by hand with then; both scans' errors."""
    (data_dir / "settings.yaml").write_text(settings, encoding="utf-8")
    runner = AgentRunner(FakeBackend([]))
    watch = Watch(http=microsoft.client, runner=runner, ms_client_id=CLIENT_ID)
    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend", watch=watch)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        scanner_of(client).wait()
        first = client.get("/api/scan").json()["last_scan"]["errors"]
        (data_dir / "settings.yaml").write_text(then, encoding="utf-8")
        return first, _scan_by_hand(client)


def test_a_scan_with_the_old_setting_name_says_which_setting_and_the_next_one_reads_the_mail_once(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    signed_in_mailbox(tmp_path, microsoft)
    microsoft.mails.append(alert_mail("lesjeudis"))

    first, second = _scans_with(
        tmp_path, microsoft, "acknowledgment_folder: Suivi\n", "updates_folder: Suivi\n"
    )

    assert f"Outlook could not be read: {OLD_KEY}." in first
    assert not [error for error in second if error.startswith("Outlook")]
    assert [mail.message_id for mail in stored_mail_reads(engine)] == [
        m.id for m in microsoft.mails
    ]
    assert len(stored_offers(engine)) == 5  # the alert was read by the first scan, never twice
    assert len(microsoft.bodies_read) == 1


def test_an_error_that_is_not_a_plain_one_still_shows_its_class_name_only(
    tmp_path: Path, microsoft: FakeMicrosoft
):
    signed_in_mailbox(tmp_path, microsoft)

    def fail(request: httpx2.Request) -> httpx2.Response:
        raise ValueError("token=abc")  # a failure whose message holds a secret

    http = httpx2.Client(transport=httpx2.MockTransport(fail))
    watch = Watch(http=http, runner=AgentRunner(FakeBackend([])), ms_client_id=CLIENT_ID)
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend", watch=watch)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        scanner_of(client).wait()
        errors = client.get("/api/scan").json()["last_scan"]["errors"]

    assert "Outlook could not be read: ValueError." in errors
    assert not [error for error in errors if "token=abc" in error]
