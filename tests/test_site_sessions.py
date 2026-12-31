"""The offer sites Chrome is signed out of, as the extension's checks say: the real app."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from extension_pages import EXTENSION, NOON
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.models import Offer, Scan
from applai.models.watch import LinkedInStop
from applai.watch.scan import Watch

SESSIONS = "/api/browser/sessions"
# Each site's page that needs a session, and where it lands signed out.
TABLE = {
    "alert_wttj": (
        "https://www.welcometothejungle.com/fr/jobs-matches",
        "https://www.welcometothejungle.com/fr/authenticate/signin",
    ),
    "alert_jobteaser": (
        "https://www.jobteaser.com/fr/dashboard",
        "https://www.jobteaser.com/fr/users/sign_in",
    ),
    "alert_hellowork": (
        "https://www.hellowork.com/fr-fr/candidat/mon-profil.html",
        "https://www.hellowork.com/fr-fr/candidat/connexion-inscription.html",
    ),
    "glassdoor": (
        "https://www.glassdoor.fr/member/profile",
        "https://www.glassdoor.fr/member/profile/login",
    ),
}
JOBTEASER, JOBTEASER_SIGN_IN = TABLE["alert_jobteaser"]
LINKEDIN, LINKEDIN_LOGIN = "https://www.linkedin.com/jobs/view/41", "https://www.linkedin.com/login"


@pytest.fixture
def now() -> list[datetime]:
    """The time the app sees, now[0], moved by a test."""
    return [NOON]


@pytest.fixture
def app(candidate_dir: Path, now: list[datetime]) -> FastAPI:
    return create_app(candidate_dir, frontend_dir=candidate_dir / "none", clock=lambda: now[0])


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _add(client: TestClient, *rows: object) -> None:
    with Session(client.app.state.engine) as session, session.begin():  # pyright: ignore
        session.add_all(rows)


def _scan(**values: Any) -> Scan:
    at = NOON.astimezone(UTC).replace(tzinfo=None)
    return Scan(user_id=1, by_hand=True, started_at=at, finished_at=at, **values)


def _asked(client: TestClient) -> list[str]:
    answer = client.get(SESSIONS, headers=EXTENSION)
    assert answer.status_code == 200, answer.text
    return [site["site"] for site in answer.json()]


def _checked(client: TestClient, site: str, url: str | None = None, started: int = 1) -> None:
    """The extension's answer: the address the page ended on, or none, a failure."""
    body = {"site": site, "started": started} | ({"url": url} if url else {})
    answer = client.post(SESSIONS, json=body, headers=EXTENSION)
    assert answer.status_code == 204, answer.text


def _sites(client: TestClient) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for row in client.get("/api/services").json()["sites"]}


def test_each_site_is_checked_once_on_a_connection_after_a_silence_and_once_per_scan(
    client: TestClient, now: list[datetime]
):
    listed = client.get(SESSIONS, headers=EXTENSION).json()
    assert {s["site"]: (s["url"], s["sign_in"]) for s in listed} == TABLE  # never LinkedIn
    for site in TABLE:
        _checked(client, site, TABLE[site][0])
    for _ in range(6):  # Chrome stays connected
        now[0] += timedelta(minutes=1)
        assert _asked(client) == []

    _add(client, _scan())
    assert _asked(client) == list(TABLE)
    for site in TABLE:
        _checked(client, site, TABLE[site][0])
    now[0] += timedelta(minutes=5)
    assert _asked(client) == []

    now[0] += timedelta(minutes=5, seconds=1)  # Chrome was closed meanwhile
    assert _asked(client) == list(TABLE)
    assert _asked(client) == []  # a second ask overlaps the first: no site is checked twice


def test_a_signed_out_site_is_checked_every_5_minutes_until_it_is_signed_in(
    client: TestClient, now: list[datetime]
):
    _asked(client)
    for site in TABLE:
        _checked(client, site, TABLE[site][site == "alert_jobteaser"])

    for started in (2, 3):
        now[0] += timedelta(minutes=4)
        assert _asked(client) == []
        now[0] += timedelta(minutes=1)
        assert _asked(client) == ["alert_jobteaser"]
        _checked(client, "alert_jobteaser", None, started)  # a failure ends nothing
    now[0] += timedelta(minutes=5)
    assert _asked(client) == ["alert_jobteaser"]
    _checked(client, "alert_jobteaser", JOBTEASER, 4)
    now[0] += timedelta(minutes=5)
    assert _asked(client) == []


def test_a_check_left_unanswered_is_asked_again(client: TestClient, now: list[datetime]):
    """Chrome ended the worker while it checked: the site is not left unknown until a scan."""
    _asked(client)
    now[0] += timedelta(minutes=5)
    assert _asked(client) == list(TABLE)


@pytest.mark.parametrize("site", TABLE)
def test_the_address_a_page_ends_on_says_signed_out_or_in(client: TestClient, site: str):
    page, sign_in = TABLE[site]
    before = _sites(client).get(site)
    assert before is None or before["connected"] is None

    _checked(client, site, sign_in)
    row = _sites(client)[site]
    assert (row["state"], row["hint"], row["sign_in_url"]) == ("orange", "sign_in", sign_in)
    assert (row["connected"], row["last_error"]) == (False, None)
    assert row["last_error_at"] == "2026-11-20T11:00:00Z"

    _checked(client, site, page)
    after = _sites(client).get(site)
    if before is None:  # Glassdoor has a row only while signed out
        assert after is None
    else:
        assert after == {**before, "connected": True}


@pytest.mark.parametrize("known", [0, 1])
@pytest.mark.parametrize(
    "url",
    [
        None,  # HTTP 403, a captcha, no answer in time
        "https://www.jobteaser.com/fr/onboarding",
        "https://www.jobteaser.com/fr/dashboard-2",
        "https://www.jobteaser.com.example.org/fr/users/sign_in",
        TABLE["alert_hellowork"][1],
        "not a url",
    ],
)
def test_any_other_end_of_a_check_leaves_what_was_known(
    client: TestClient, url: str | None, known: int
):
    _checked(client, "alert_jobteaser", TABLE["alert_jobteaser"][known])
    before = _sites(client)["alert_jobteaser"]

    _checked(client, "alert_jobteaser", url, 2)

    assert before["connected"] is not bool(known)
    assert _sites(client)["alert_jobteaser"] == before


def test_applai_takes_the_site_and_an_address_only_and_gives_its_own_sign_in_page(
    client: TestClient,
):
    posted = JOBTEASER_SIGN_IN + "/?next=https://evil.example.org"
    _checked(client, "alert_jobteaser", posted)
    assert _sites(client)["alert_jobteaser"]["sign_in_url"] == JOBTEASER_SIGN_IN

    for body, status in (
        ({"site": "alert_jobteaser", "started": 2, "html": "<html></html>"}, 422),
        ({"site": "alert_indeed", "started": 2, "url": JOBTEASER_SIGN_IN}, 404),
    ):
        assert client.post(SESSIONS, json=body, headers=EXTENSION).status_code == status
    page = {"Origin": "https://www.jobteaser.com"}  # a web page is not the extension
    assert client.post(SESSIONS, json={}, headers=page).status_code == 403


def test_a_sign_out_is_shown_before_an_offer_not_read_on_the_site_and_the_extension(
    client: TestClient,
):
    client.get("/api/browser/pages", headers=EXTENSION)  # connected
    failed_at = NOON.astimezone(UTC).replace(tzinfo=None)
    _add(
        client,
        Offer(
            user_id=1,
            url="https://ecole.jobteaser.com/fr/job-offers/9",
            title="Data",
            company="Givre",
            source="alert_jobteaser",
            detail_error="HTTP 500",
            page_failed_at=failed_at,
        ),
    )
    red = _sites(client)
    assert [red[id]["last_error"] for id in ("alert_jobteaser", "extension")] == ["HTTP 500"] * 2

    _checked(client, "alert_jobteaser", JOBTEASER_SIGN_IN)
    out = _sites(client)
    assert (out["alert_jobteaser"]["hint"], out["alert_jobteaser"]["last_error"]) == (
        "sign_in",
        None,
    )
    assert out["extension"]["last_error"] is None

    _checked(client, "alert_jobteaser", JOBTEASER)  # what was not read shows again
    assert _sites(client)["alert_jobteaser"] == {**red["alert_jobteaser"], "connected": True}


def test_a_sign_out_keeps_the_sites_good_reads_in_the_extensions_row(client: TestClient):
    at = NOON.astimezone(UTC).replace(tzinfo=None)
    offer: dict[str, Any] = {"user_id": 1, "title": "Data", "company": "Givre"}
    _add(
        client,
        Offer(
            **offer,
            url="https://www.hellowork.com/fr-fr/emplois/4242.html",
            source="alert_hellowork",
            detail_error="HTTP 500",
            page_failed_at=at - timedelta(days=9),
        ),
        Offer(
            **offer,
            url="https://ecole.jobteaser.com/fr/job-offers/9",
            source="alert_jobteaser",
            closed_checked_at=at,
        ),
    )
    client.get("/api/browser/pages", headers=EXTENSION)  # connected
    before = _sites(client)["extension"]
    assert before["state"] != "red"

    _checked(client, "alert_jobteaser", JOBTEASER_SIGN_IN)

    assert _sites(client)["extension"] == before


def test_linkedin_is_signed_out_by_a_page_read_there_and_cleared_by_the_next(
    client: TestClient, now: list[datetime], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("APPLAI_LINKEDIN_MCP", "linkedin-mcp")
    _asked(client)
    _checked(client, "alert_linkedin", f"{LINKEDIN_LOGIN}?session_redirect=%2Fjobs%2Fview%2F41")
    row = _sites(client)["alert_linkedin"]
    assert (row["hint"], row["sign_in_url"]) == ("sign_in", LINKEDIN_LOGIN)
    for site in TABLE:
        _checked(client, site)
    now[0] += timedelta(minutes=5)
    assert _asked(client) == []  # never checked by itself

    _checked(client, "alert_linkedin", "https://www.linkedin.com/checkpoint/challenge", 2)
    assert _sites(client)["alert_linkedin"]["hint"] == "sign_in"
    _checked(client, "alert_linkedin", LINKEDIN, 3)
    row = _sites(client)["alert_linkedin"]
    assert (row["state"], row["hint"], row["connected"]) == ("green", None, True)


def test_a_stop_of_the_linkedin_account_stays_shown_over_a_sign_out(client: TestClient):
    at = NOON.astimezone(UTC).replace(tzinfo=None)
    _add(client, LinkedInStop(user_id=1, code="linkedin_rate_limited", stopped_at=at))
    _checked(client, "alert_linkedin", LINKEDIN_LOGIN)

    row = _sites(client)["alert_linkedin"]
    assert (row["state"], row["hint"]) == ("red", "linkedin_rate_limited")
    assert "stop_id" in row and "sign_in_url" not in row


@pytest.mark.parametrize("site", ["alert_jobteaser", "alert_linkedin"])
def test_of_two_checks_that_overlap_the_answer_of_the_later_one_stays(
    client: TestClient, site: str
):
    page, sign_in = TABLE.get(site, (LINKEDIN, LINKEDIN_LOGIN))
    _checked(client, site, page, started=2_000)
    _checked(client, site, sign_in, started=1_000)  # began first, answers last
    assert "sign_in_url" not in _sites(client)[site]

    _checked(client, site, sign_in, started=4_000)
    _checked(client, site, page, started=3_000)
    assert _sites(client)[site]["sign_in_url"] == sign_in


def test_restarted_applai_says_no_site_signed_out_and_checks_each_again(app: FastAPI):
    with TestClient(app, base_url="http://127.0.0.1") as client:
        _add(client, _scan())
        _asked(client)
        _checked(client, "alert_jobteaser", JOBTEASER_SIGN_IN)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert _sites(client)["alert_jobteaser"]["connected"] is None
        assert "sign_in_url" not in _sites(client)["alert_jobteaser"]
        assert _asked(client) == list(TABLE)


def test_signed_in_again_ends_the_sign_out_the_last_scan_recorded_and_nothing_else(
    client: TestClient,
):
    _add(client, _scan(errors=["wttj_signed_out", "linkedin_not_set"]))
    page, sign_in = TABLE["alert_wttj"]

    def errors() -> list[str]:
        rows = {row["id"]: row for row in client.get("/api/services").json()["applai"]}
        return rows["scan"]["last_error"].split("; ")

    _checked(client, "alert_wttj", sign_in)
    _checked(client, "alert_wttj", None, 2)
    _checked(client, "alert_jobteaser", JOBTEASER)
    assert errors() == ["wttj_signed_out", "linkedin_not_set"]
    _checked(client, "alert_wttj", page, 3)
    assert errors() == ["linkedin_not_set"]


def test_signed_in_again_reads_the_matches_the_sign_out_left_unread(candidate_dir: Path):
    """Else no error is left, and a scan by hand is refused while they stay unread."""
    http = httpx2.Client(transport=httpx2.MockTransport(lambda _: httpx2.Response(404)))
    watch = Watch(http=http, runner=AgentRunner(FakeBackend([])), ms_client_id=None)
    app = create_app(
        candidate_dir, frontend_dir=candidate_dir / "none", watch=watch, clock=lambda: NOON
    )
    page, sign_in = TABLE["alert_wttj"]
    matches = "/api/browser/wttj-matches"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _add(client, _scan())
        url = client.get(matches, headers=EXTENSION).json()["url"]
        sent = {"page": 1, "url": url, "html": "<p>Parlez-nous de vous</p>"}
        assert client.post(matches, json=sent, headers=EXTENSION).status_code == 200
        _checked(client, "alert_wttj", sign_in)
        assert client.get(matches, headers=EXTENSION).json() == {"url": None}

        _checked(client, "alert_wttj", page, 2)

        assert client.get(matches, headers=EXTENSION).json() == {"url": url}


def test_the_demo_checks_nothing(candidate_dir: Path):
    app = create_app(candidate_dir, frontend_dir=candidate_dir / "none", demo=True)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert _asked(client) == []
