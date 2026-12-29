"""A source whose alert mails stopped says so: real SQLite, real migrations, real app."""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fake_microsoft import CLIENT_ID, FakeMicrosoft, Mail, microsoft, signed_in_mailbox
from fastapi.testclient import TestClient
from scan_setup import NOON, Clock, clock, data_dir, scanner_of, seed_rows

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.models import LinkedInStop, MailRead, Offer, Scan
from applai.watch.alerts import SOURCES
from applai.watch.linkedin import COMMAND_VARIABLE
from applai.watch.mail import CLIENT_ID_VARIABLE
from applai.watch.scan import Watch, utc

__all__ = ["clock", "data_dir", "microsoft"]

SENDERS = {source: sender for sender, source in SOURCES.items()}
HELLOWORK = "alert_hellowork"


def _ago(days: float) -> datetime:
    return utc(NOON - timedelta(days=days))


def _alerts(source: str, last_days_ago: float, count: int = 5, **kw: Any) -> list[MailRead]:
    """count alerts of the source, a day apart, the last one last_days_ago."""
    return [
        MailRead(
            user_id=1,
            message_id=f"{source}-{last_days_ago}-{i}",
            sender=SENDERS[source],
            received_at=_ago(last_days_ago + i),
            **kw,
        )
        for i in range(count)
    ]


def _scan(days_ago: float = 0, errors: list[str] | None = None) -> Scan:
    at = _ago(days_ago)
    return Scan(user_id=1, by_hand=False, started_at=at, finished_at=at, errors=errors or [])


@contextmanager
def _app(data_dir: Path, clock: Clock, *rows: Any, watch: Watch | None = None) -> Generator[Any]:
    if rows:
        seed_rows(data_dir, *rows)
    app = create_app(data_dir, frontend_dir=data_dir / "none", clock=clock, watch=watch)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _row(client: TestClient, source: str = HELLOWORK) -> dict[str, Any]:
    services = client.get("/api/services").json()
    return next(row for row in services["sites"] if row["id"] == source)


def _click(client: TestClient, last_alert_at: str, source: str = HELLOWORK) -> int:
    body = {"last_alert_at": last_alert_at}
    return client.post(f"/api/alerts/{source}/stop", json=body).status_code


def _shown(row: dict[str, Any]) -> tuple[str, str | None, str | None]:
    return row["state"], row["hint"], row.get("last_alert_at")


SILENT = ("orange", "alert_silent", "2026-11-15T11:00:00Z")  # 5 days before NOON
GREEN = ("green", None, None)


@pytest.mark.parametrize("source", [HELLOWORK, "alert_lesjeudis", "alert_linkedin"])
@pytest.mark.parametrize(("count", "days", "shown"), [(5, 5, SILENT), (4, 5, GREEN), (5, 3, GREEN)])
def test_a_daily_source_is_orange_after_4_days_of_silence_once_regular(
    data_dir: Path,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    count: int,
    days: int,
    shown: tuple[str, str | None, str | None],
):
    monkeypatch.setenv(COMMAND_VARIABLE, "linkedin-mcp")
    with _app(data_dir, clock, *_alerts(source, days, count), _scan()) as client:
        assert _shown(_row(client, source)) == shown


@pytest.mark.parametrize("source", ["alert_jobteaser", "alert_google"])
@pytest.mark.parametrize(("days", "state"), [(13, "green"), (15, "orange")])
def test_jobteaser_and_google_wait_14_days(
    data_dir: Path, clock: Clock, source: str, days: int, state: str
):
    with _app(data_dir, clock, *_alerts(source, days), _scan()) as client:
        assert _row(client, source)["state"] == state


def test_a_source_with_offers_and_no_alert_mail_never_warns(data_dir: Path, clock: Clock):
    offer = Offer(
        user_id=1,
        url="https://jobs.example.org/heron",
        title="Data engineer",
        company="Héron Data",
        source="alert_wttj",
    )
    with _app(data_dir, clock, offer, _scan()) as client:
        assert _shown(_row(client, "alert_wttj")) == GREEN


@pytest.mark.parametrize("failed_scans", [0, 25])
def test_silence_is_counted_up_to_the_last_good_read_of_the_mailbox(
    data_dir: Path, clock: Clock, failed_scans: int
):
    failed = [
        _scan(i / 4, ["Outlook connection expired: run applai mail login."])
        for i in range(failed_scans)
    ]
    with _app(data_dir, clock, *_alerts(HELLOWORK, 10), _scan(10), *failed) as client:
        assert _shown(_row(client)) == GREEN
        if failed_scans:
            assert client.get("/api/services").json()["mailbox"][0]["state"] == "red"


def test_a_scan_with_another_error_is_a_good_read_of_the_mailbox(data_dir: Path, clock: Clock):
    other = _scan(0, ["A job alert was not read: unknown layout."])
    with _app(data_dir, clock, *_alerts(HELLOWORK, 5), other) as client:
        assert _shown(_row(client)) == SILENT


def test_a_red_row_stays_red_with_its_own_hint(
    data_dir: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
):
    failed = Offer(
        user_id=1,
        url="https://jobs.example.org/bruyere",
        title="Data engineer",
        company="Atelier Bruyère",
        source=HELLOWORK,
        detail_error="HTTP 403",
    )
    rows = [*_alerts(HELLOWORK, 5), *_alerts("alert_linkedin", 5), _scan(), failed]
    monkeypatch.delenv(COMMAND_VARIABLE, raising=False)
    with _app(data_dir, clock, *rows) as client:
        hellowork, linkedin = _row(client), _row(client, "alert_linkedin")
    assert _shown(hellowork) == ("red", "check_offer_pages", None)
    assert _shown(linkedin) == ("red", "connect_linkedin", None)

    monkeypatch.setenv(COMMAND_VARIABLE, "linkedin-mcp")
    stop = LinkedInStop(user_id=1, code="linkedin_rate_limited", stopped_at=_ago(1))
    with _app(data_dir, clock, stop) as client:
        row = _row(client, "alert_linkedin")
    assert _shown(row) == ("red", "linkedin_rate_limited", None)


def test_the_silence_shows_again_once_a_linkedin_stop_is_over(
    data_dir: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv(COMMAND_VARIABLE, "linkedin-mcp")
    with _app(data_dir, clock, *_alerts("alert_linkedin", 5), _scan()) as client:
        seed_rows(
            data_dir, LinkedInStop(user_id=1, code="linkedin_rate_limited", stopped_at=_ago(1))
        )
        stop_id = _row(client, "alert_linkedin")["stop_id"]
        client.post(f"/api/linkedin/stops/{stop_id}/resume")
        assert _shown(_row(client, "alert_linkedin")) == SILENT


def test_an_alert_whose_offers_could_not_be_read_counts_as_received(data_dir: Path, clock: Clock):
    unread = _alerts(HELLOWORK, 1, 1, error="unknown layout")
    with _app(data_dir, clock, *_alerts(HELLOWORK, 5), *unread, _scan()) as client:
        assert _shown(_row(client)) == GREEN


def _watch(data_dir: Path, microsoft: FakeMicrosoft, monkeypatch: pytest.MonkeyPatch) -> Watch:
    monkeypatch.setenv(CLIENT_ID_VARIABLE, CLIENT_ID)
    signed_in_mailbox(data_dir, microsoft)
    return Watch(http=microsoft.client, runner=AgentRunner(FakeBackend([])), ms_client_id=CLIENT_ID)


def _run_scan(client: TestClient) -> None:
    scanner = scanner_of(client)
    scanner.start(by_hand=True, force=True)
    scanner.wait(10)


def test_a_scan_that_reads_a_new_alert_turns_the_row_green(
    data_dir: Path, clock: Clock, microsoft: FakeMicrosoft, monkeypatch: pytest.MonkeyPatch
):
    watch = _watch(data_dir, microsoft, monkeypatch)
    with _app(data_dir, clock, *_alerts(HELLOWORK, 5), _scan(), watch=watch) as client:
        assert _shown(_row(client)) == SILENT
        received = NOON - timedelta(hours=1)
        microsoft.mails = [Mail("new", SENDERS[HELLOWORK], received, "<p>Rien.</p>")]
        _run_scan(client)
        assert _shown(_row(client)) == GREEN


def test_a_stopped_alert_stays_green_until_a_new_alert_goes_silent_too(
    data_dir: Path, clock: Clock, microsoft: FakeMicrosoft, monkeypatch: pytest.MonkeyPatch
):
    watch = _watch(data_dir, microsoft, monkeypatch)
    with _app(data_dir, clock, *_alerts(HELLOWORK, 5), _scan(), watch=watch) as client:
        assert _click(client, SILENT[2]) == 204
        assert _shown(_row(client)) == GREEN
    with _app(data_dir, clock, watch=watch) as client:  # a restart
        clock.now += timedelta(days=1)
        _run_scan(client)
        assert _shown(_row(client)) == GREEN

        received = clock.now - timedelta(hours=1)
        microsoft.mails = [Mail("new", SENDERS[HELLOWORK], received, "<p>Rien.</p>")]
        _run_scan(client)
        clock.now += timedelta(days=5)
        _run_scan(client)
        assert _row(client)["state"] == "orange"


def test_a_stale_click_a_second_click_and_an_unknown_source(data_dir: Path, clock: Clock):
    with _app(data_dir, clock, *_alerts(HELLOWORK, 12), _scan()) as client:
        stale = _row(client)["last_alert_at"]
    with _app(data_dir, clock, *_alerts(HELLOWORK, 5)) as client:  # a newer alert was read
        assert _click(client, stale) == 204
        assert _shown(_row(client)) == SILENT
        assert [_click(client, SILENT[2]), _click(client, SILENT[2])] == [204, 204]
        assert _click(client, stale) == 204  # does not undo the newer click
        assert _shown(_row(client)) == GREEN
        assert _click(client, SILENT[2], "alert_unknown") == 404
        assert _click(client, "2026-11-15T11:00:00") == 422  # no time zone: not what a row shows
