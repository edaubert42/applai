"""LinkedIn's first warning stops every use of the candidate's account until they resume (#1422),
through the real app: its scan, its extension routes, its Settings rows."""

import json
import shlex
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from threading import Thread
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from scan_setup import NOON, PARIS, SITE, Clock, Network, scanner_of, seed_rows
from scan_setup import app as app  # fixture
from scan_setup import backend as backend  # fixture
from scan_setup import cards as cards  # fixture
from scan_setup import clock as clock  # fixture
from scan_setup import data_dir as data_dir  # fixture
from scan_setup import network as network  # fixture
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.app import create_app
from applai.database import open_database
from applai.models import Application, LinkedInStop, Offer, Scan
from applai.watch.linkedin import COMMAND_VARIABLE

SERVER = Path(__file__).parent / "fixtures" / "linkedin_mcp_server.py"
EXT_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXT = {"Origin": f"chrome-extension://{EXT_ID}"}
CODES = ["rate_limited", "account_restricted", "auth_required"]
JOB = {"sections": {"job_posting": "Pivoine Analytics recrute.\nPython, SQL."}}
BOARD = "https://www.hellowork.com/emplois/42.html"
FIRST, SECOND, THIRD = "4000000001", "4000000002", "4000000003"
AT_NOON = "2026-11-20T11:00:00Z"


class Server:
    """The fictional LinkedIn MCP server: what it answers, the jobs asked, how often it started."""

    def __init__(self, directory: Path) -> None:
        self._files = [directory / name for name in ("jobs.json", "calls.jsonl", "starts.txt")]
        self.command = shlex.join([sys.executable, str(SERVER), *map(str, self._files)])

    def serve(self, **jobs: Any) -> None:
        self._files[0].write_text(json.dumps({job.strip("_"): JOB | v for job, v in jobs.items()}))

    def _lines(self, index: int) -> list[str]:
        file = self._files[index]
        return file.read_text().splitlines() if file.exists() else []

    def asked(self) -> list[str]:
        return [json.loads(line)["arguments"]["job_id"] for line in self._lines(1)]

    def starts(self) -> int:
        return len(self._lines(2))


@pytest.fixture
def server(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Server:
    (data_dir / "settings.yaml").write_text(f"extension_id: {EXT_ID}\n")
    server = Server(data_dir)
    monkeypatch.setenv(COMMAND_VARIABLE, server.command)
    return server


def _linkedin(job_id: str) -> Offer:
    return Offer(
        user_id=1,
        url=f"https://www.linkedin.com/comm/jobs/view/{job_id}/?trackingId=x",
        title="Data engineer",
        company="Pivoine Analytics",
        source="alert_linkedin",
    )


def _google(slug: str = "a") -> Offer:
    return Offer(
        user_id=1,
        url=f"https://www.google.com/search?q={slug}",
        title="Data engineer",
        company="Pivoine Analytics",
        source="alert_google",
    )


def _page(*urls: str) -> dict[str, str]:
    links = "".join(f'<a href="{url}">Postuler sur Site</a>' for url in urls)
    return {"html": f"<ul><li><h2>Data engineer</h2><div>Pivoine Analytics</div>{links}</li></ul>"}


def _job_page(job_id: str) -> str:
    return f"https://fr.linkedin.com/jobs/view/{job_id}"


def _send_page(client: TestClient, offer_id: int, *urls: str) -> None:
    sent = client.post(f"/api/browser/pages/{offer_id}", json=_page(*urls), headers=EXT)
    assert sent.status_code == 204


def _listed(client: TestClient) -> list[int]:
    return [page["offer_id"] for page in client.get("/api/browser/pages", headers=EXT).json()]


def _stored(data_dir: Path) -> dict[int, tuple[str, str | None]]:
    """Each offer's state and error."""
    engine = open_database(data_dir)
    with Session(engine) as session:
        offers = {o.id: (o.state, o.detail_error) for o in session.scalars(select(Offer))}
    engine.dispose()
    return offers


def _stops(data_dir: Path) -> list[tuple[str, datetime, bool]]:
    """Each stop kept: its code, its time, whether the candidate resumed after it."""
    engine = open_database(data_dir)
    with Session(engine) as session:
        kept = session.scalars(select(LinkedInStop).order_by(LinkedInStop.id))
        stops = [(stop.code, stop.stopped_at, stop.resumed_at is not None) for stop in kept]
    engine.dispose()
    return stops


def _rows(client: TestClient) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for row in client.get("/api/services").json()["sites"]}


def _scan(client: TestClient) -> list[str]:
    """Scan by hand to its end; its errors, less Outlook's, which no test sets up."""
    assert client.post("/api/scan", params={"force": True}).status_code == 202
    return _scan_errors(client)


def _scan_errors(client: TestClient) -> list[str]:
    scanner_of(client).wait()
    errors = client.get("/api/scan").json()["last_scan"]["errors"]
    return [error for error in errors if not error.startswith("Outlook ")]


def _resume(client: TestClient, stop_id: int) -> None:
    assert client.post(f"/api/linkedin/stops/{stop_id}/resume").status_code == 204


@pytest.mark.parametrize("code", CODES)
def test_the_first_warning_ends_the_run_and_shows_on_the_scan_and_on_the_linkedin_row(
    data_dir: Path, app: FastAPI, server: Server, code: str
):
    server.serve(_4000000001={"_error_code": code}, _4000000002={})
    first, second = seed_rows(data_dir, _linkedin(FIRST), _linkedin(SECOND))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        errors = _scan_errors(client)
        row = _rows(client)["alert_linkedin"]

    kept = f"linkedin_{code}"
    assert server.asked() == [FIRST]
    assert _stored(data_dir) == {first: ("new", kept), second: ("new", None)}
    assert _stops(data_dir) == [(kept, datetime(2026, 11, 20, 11, 0), False)]
    assert errors == [kept]
    assert (row["state"], row["hint"], row["last_error"]) == ("red", kept, kept)
    assert (row["last_error_at"], row["stop_id"]) == (AT_NOON, 1)


@pytest.mark.parametrize("code", ["network", "page_unreadable", "a_code_of_tomorrow", ["odd"]])
def test_another_code_stops_nothing_but_the_run_after_3_failures(
    data_dir: Path, app: FastAPI, server: Server, code: Any
):
    server.serve(**{f"_400000000{i}": {"_error_code": code} for i in range(1, 5)})
    ids = seed_rows(data_dir, *(_linkedin(f"400000000{i}") for i in range(1, 5)))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        errors = _scan_errors(client)
        row = _rows(client)["alert_linkedin"]

    assert server.asked() == [FIRST, SECOND, THIRD]
    failed = [f"linkedin_offer:{offer_id}:linkedin_not_read" for offer_id in ids[:3]]
    assert errors == [*failed, "linkedin_scan_stopped:3"]
    assert _stops(data_dir) == [] and "stop_id" not in row
    assert (row["state"], row["hint"]) == ("red", "check_linkedin")


def test_while_stopped_neither_a_scan_nor_a_restart_nor_a_new_day_starts_the_server(
    data_dir: Path, app: FastAPI, server: Server, network: Network, clock: Clock
):
    server.serve(_4000000001={"_error_code": "auth_required"}, _4000000002={})
    first, second = seed_rows(data_dir, _linkedin(FIRST), _linkedin(SECOND))
    network.pages[f"{SITE}/public"] = (200, "<main><p>Python et SQL.</p></main>")
    stopped = {first: ("new", "linkedin_auth_required"), second: ("new", None)}

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scan_errors(client)
        server.serve(_4000000001={}, _4000000002={})  # LinkedIn would answer again
        (public,) = seed_rows(
            data_dir,
            Offer(user_id=1, url=f"{SITE}/public", title="Data", company="Pivoine Analytics"),
        )
        assert _scan(client) == ["linkedin_auth_required"]  # says so once, not as a success
    assert _stored(data_dir) == stopped | {public: ("triaged", None)}  # the rest of it went on

    clock.now = datetime(2026, 11, 21, 12, 0, tzinfo=PARIS)
    again = create_app(data_dir, frontend_dir=data_dir / "none", watch=app.state.watch, clock=clock)
    with TestClient(again, base_url="http://127.0.0.1") as client:  # scans at its start
        assert _scan_errors(client) == ["linkedin_auth_required"]
        assert _rows(client)["alert_linkedin"]["last_error_at"] == AT_NOON

    assert _stored(data_dir) == stopped | {public: ("triaged", None)}
    assert (server.asked(), server.starts()) == ([FIRST], 1)


@pytest.mark.parametrize("cards", [2])
def test_a_google_offer_read_alone_waits_while_stopped_and_is_read_after_the_resume(
    data_dir: Path, app: FastAPI, server: Server, network: Network, clock: Clock
):
    server.serve(_4000000001={"_error_code": "rate_limited"}, _4000000002={})
    network.pages[BOARD] = (200, "<main>Texte HelloWork.</main>")
    seed_rows(data_dir, _linkedin(FIRST))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scan_errors(client)
        alone, on_board = seed_rows(data_dir, _google("a"), _google("b"))
        assert _listed(client) == [alone, on_board]
        _send_page(client, alone, _job_page(SECOND))
        _send_page(client, on_board, _job_page(SECOND), BOARD)
        waiting = _stored(data_dir)
        assert (waiting[alone], waiting[on_board]) == (("new", None), ("triaged", None))
        assert alone not in _listed(client)  # not asked again each minute
        rows = _rows(client)
        assert "red" not in (rows["alert_google"]["state"], rows["extension"]["state"])
        assert (server.asked(), server.starts()) == ([FIRST], 1)

        server.serve(_4000000001={}, _4000000002={})
        _resume(client, 1)
        clock.now += timedelta(hours=1)
        _scan(client)
        assert alone in _listed(client)
        clock.now += timedelta(minutes=1)
        _send_page(client, alone, _job_page(SECOND))

    assert _stored(data_dir)[alone][0] != "new"
    assert server.asked() == [FIRST, FIRST, SECOND]


def test_a_warning_on_a_google_offer_read_alone_stops_the_scan_and_blames_linkedin_only(
    data_dir: Path, app: FastAPI, server: Server
):
    server.serve(_4000000001={}, _4000000002={"_error_code": "account_restricted"})
    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scan_errors(client)
        google, linkedin = seed_rows(data_dir, _google(), _linkedin(FIRST))
        _listed(client)  # the extension is connected
        _send_page(client, google, _job_page(SECOND), _job_page(THIRD))
        rows, listed = _rows(client), _listed(client)
        errors = _scan(client)

    kept = "linkedin_account_restricted"
    assert _stored(data_dir) == {google: ("new", kept), linkedin: ("new", None)}
    assert {k: row["state"] for k, row in rows.items() if row["state"] == "red"} == {
        "alert_linkedin": "red"
    }
    assert (listed, errors, server.asked()) == ([], [kept], [SECOND])


def test_a_warning_on_an_offer_of_the_public_search_shows_on_the_linkedin_row_only(
    data_dir: Path, app: FastAPI, server: Server
):
    server.serve(_4000000001={"_error_code": "rate_limited"})
    offer = _linkedin(FIRST)
    offer.source = "search_linkedin"
    seed_rows(data_dir, offer)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        errors, rows = _scan_errors(client), _rows(client)

    alert, search = rows["alert_linkedin"], rows["search_linkedin"]
    assert errors == ["linkedin_rate_limited"]
    assert (alert["state"], alert["hint"], alert["stop_id"]) == ("red", "linkedin_rate_limited", 1)
    assert (search["state"], search["hint"], search["last_error"]) == ("green", None, None)


@pytest.mark.parametrize("cards", [2])
def test_resume_calls_nothing_the_next_scan_reads_and_a_new_warning_stops_with_its_own_time(
    data_dir: Path, app: FastAPI, server: Server, clock: Clock
):
    server.serve(_4000000001={"_error_code": "rate_limited"}, _4000000002={})
    first, second = seed_rows(data_dir, _linkedin(FIRST), _linkedin(SECOND))

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _resume(client, 7)  # nothing is stopped yet, or no such stop
        _scan_errors(client)
        server.serve(_4000000001={}, _4000000002={"_error_code": "auth_required"})
        _resume(client, 1)
        _resume(client, 1)
        row = _rows(client)["alert_linkedin"]
        assert (row["state"], row["hint"], "stop_id" in row) == ("green", None, False)
        assert _stored(data_dir)[first] == ("new", None)  # no error that says to resume is left
        assert (server.asked(), server.starts()) == ([FIRST], 1)

        clock.now += timedelta(hours=1)
        assert _scan(client) == ["linkedin_auth_required"]
        _resume(client, 1)  # a late click on the first stop leaves the second, which it never saw
        row = _rows(client)["alert_linkedin"]

    assert (row["state"], row["hint"], row["stop_id"]) == ("red", "linkedin_auth_required", 2)
    assert row["last_error_at"] == "2026-11-20T12:00:10Z"  # 10 s after the scan's first read
    assert [stop[2] for stop in _stops(data_dir)] == [True, False]
    assert _stored(data_dir) == {
        first: ("triaged", None),
        second: ("new", "linkedin_auth_required"),
    }


def test_a_scan_sees_the_stop_another_run_kept_while_it_waited_before_its_next_call(
    data_dir: Path, app: FastAPI, server: Server, clock: Clock
):
    server.serve(_4000000001={}, _4000000002={})
    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scan_errors(client)
        first, second = seed_rows(data_dir, _linkedin(FIRST), _linkedin(SECOND))

        def warned() -> None:  # another applAI on this database, while the scan waits its 10 s
            clock.on_sleep = lambda: None
            seed_rows(data_dir, _stop("rate_limited"))

        clock.on_sleep = warned
        errors = _scan(client)

    assert (server.asked(), errors) == ([FIRST], ["linkedin_rate_limited"])
    stored = _stored(data_dir)
    assert (stored[first][0], stored[second]) == ("triaged", ("new", None))


@pytest.mark.parametrize("warned", ["scan", "read_alone"])
def test_a_run_that_waited_for_the_call_of_a_warned_one_calls_nothing(
    data_dir: Path, app: FastAPI, server: Server, clock: Clock, tmp_path: Path, warned: str
):
    answer, kept = tmp_path / "answer", "linkedin_rate_limited"
    held = {"_error_code": "rate_limited", "_until": str(answer)}
    server.serve(_4000000001=held, _4000000002=held)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scan_errors(client)
        linkedin, google = seed_rows(data_dir, _linkedin(FIRST), _google())
        runs = {
            "scan": Thread(target=_scan, args=(client,)),
            "read_alone": Thread(target=_send_page, args=(client, google, _job_page(SECOND))),
        }
        runs.pop(warned).start()
        _until(lambda: len(server.asked()) == 1)
        clock.now += timedelta(seconds=10)
        (other,) = runs.values()
        other.start()
        other.join(0.5)  # time for its call, if it could make one
        assert other.is_alive()
        answer.touch()
        other.join(30)
        assert _scan_errors(client) == [kept]
        assert client.get("/api/scan").json()["linkedin_reads_today"] == 1  # none for the other

    first, second = (linkedin, google) if warned == "scan" else (google, linkedin)
    assert server.asked() == [FIRST if warned == "scan" else SECOND]
    assert [stop[0] for stop in _stops(data_dir)] == [kept]
    assert _stored(data_dir) == {first: ("new", kept), second: ("new", None)}


def test_the_resume_of_the_stop_shown_leaves_a_later_one_the_candidate_did_not_see(
    data_dir: Path, app: FastAPI, server: Server
):
    offer = _linkedin(FIRST)
    offer.detail_error = "linkedin_auth_required"
    seed_rows(data_dir, _stop("rate_limited"), _stop("auth_required"))
    (offer_id,) = seed_rows(data_dir, offer)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scan_errors(client)
        _resume(client, 1)
        assert _rows(client)["alert_linkedin"]["stop_id"] == 2
        assert _stored(data_dir) == {offer_id: ("new", "linkedin_auth_required")}
        _resume(client, 2)
        assert "stop_id" not in _rows(client)["alert_linkedin"]

    assert (_stored(data_dir), server.asked()) == ({offer_id: ("new", None)}, [])


def _stop(code: str) -> LinkedInStop:
    noon = NOON.replace(tzinfo=None) - timedelta(hours=1)  # UTC
    return LinkedInStop(user_id=1, code=f"linkedin_{code}", stopped_at=noon)


def _until(done: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not done():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_while_stopped_the_extension_is_given_no_linkedin_page(
    data_dir: Path, app: FastAPI, server: Server
):
    server.serve(_4000000001={"_error_code": "auth_required"})
    seed_rows(data_dir, _linkedin(FIRST))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scan_errors(client)
        closing, applied = _linkedin(SECOND), _linkedin(THIRD)
        closing.state, applied.state = "triaged", "accepted"
        closing_id, applied_id = seed_rows(data_dir, closing, applied)
        link = Application(
            user_id=1, offer_id=applied_id, state="created", form_url_error="linkedin_waiting"
        )
        seed_rows(data_dir, link)
        asked = [client.get(f"/api/browser/{p}", headers=EXT) for p in ("pages", "apply-links")]
        assert [answer.json() for answer in asked] == [[], []]
        _resume(client, 1)
        assert closing_id in _listed(client)
        assert len(client.get("/api/browser/apply-links", headers=EXT).json()) == 1


@pytest.mark.parametrize("slow", ["scan", "read_alone"])
def test_a_stop_kept_while_a_server_starts_is_seen_before_the_call(
    data_dir: Path,
    app: FastAPI,
    server: Server,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    slow: str,
):
    server.serve(_4000000001={}, _4000000002={})
    started, release = tmp_path / "started", tmp_path / "release"
    wait = f"touch {started}; while [ ! -e {release} ]; do sleep 0.01; done; exec {server.command}"
    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scan_errors(client)
        linkedin, google = seed_rows(data_dir, _linkedin(FIRST), _google())
        monkeypatch.setenv(COMMAND_VARIABLE, shlex.join(["sh", "-c", wait]))
        run = {
            "scan": Thread(target=_scan, args=(client,)),
            "read_alone": Thread(target=_send_page, args=(client, google, _job_page(SECOND))),
        }[slow]
        run.start()
        _until(started.exists)
        seed_rows(data_dir, _stop("rate_limited"))  # by another applAI on this database
        release.touch()
        run.join(30)

    assert (server.asked(), len(_stops(data_dir))) == ([], 1)
    assert _stored(data_dir) == {linkedin: ("new", None), google: ("new", None)}


def test_after_the_resume_no_screen_still_says_applai_is_stopped(
    data_dir: Path, app: FastAPI, server: Server
):
    server.serve(_4000000001={"_error_code": "auth_required"})
    seed_rows(data_dir, _linkedin(FIRST))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scan_errors(client)
        asked = _google()
        asked.state, asked.reread_error = "triaged", "linkedin_auth_required"
        (asked_id,) = seed_rows(data_dir, asked)
        _resume(client, 1)
        errors = client.get("/api/scan").json()["last_scan"]["errors"]
        services = client.get("/api/services").text

    assert not [error for error in errors if error.startswith("linkedin")]
    assert "linkedin_auth_required" not in services
    engine = open_database(data_dir)
    with Session(engine) as session:
        assert session.get_one(Offer, asked_id).reread_error is None
    engine.dispose()


@pytest.mark.parametrize(
    ("resumed", "status", "wait_s"),
    [("after the scan", 202, None), ("during it", 202, None), ("before it", 429, 1200)],
)
def test_the_cooldown_of_the_last_scan_ends_with_a_resume_it_did_not_start_after(
    data_dir: Path, app: FastAPI, server: Server, resumed: str, status: int, wait_s: int | None
):
    code, started = "linkedin_auth_required", datetime(2026, 11, 20, 10, 45)  # UTC
    stop = LinkedInStop(user_id=1, code=code, stopped_at=started - timedelta(hours=1))
    minutes = {"during it": 2, "before it": -2}.get(resumed)
    stop.resumed_at = None if minutes is None else started + timedelta(minutes=minutes)
    last = Scan(user_id=1, by_hand=False, started_at=started, new_offers=0)
    last.finished_at = started + timedelta(minutes=5)
    last.errors = [code] if minutes is None else []
    stop_id, _ = seed_rows(data_dir, stop, last)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _resume(client, stop_id)
        assert client.get("/api/scan").json()["manual_scan_in_s"] == wait_s
        assert client.post("/api/scan").status_code == status
