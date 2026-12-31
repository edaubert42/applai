"""Service health API (/api/services): real SQLite, real migrations, real FastAPI app."""

import importlib
import json
import pkgutil
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import get_args
from zoneinfo import ZoneInfo

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import applai
from applai.app import create_app
from applai.chrome.extension import shipped_extension_version
from applai.control.services import Hint
from applai.database import open_database
from applai.form.review.problems import CV_MISSING, CV_OTHER_DAY, LETTER_MISSING, UNFILLED
from applai.form.validation import SendReason
from applai.models import AgentRun, Offer, OfferOrigin, OfferState, Scan, StateChange
from applai.offers.closed import failed_in_browser, read_in_browser
from applai.offers.triage import TRIAGE_MODEL
from applai.texts.correct import NOT_JUDGED
from applai.texts.cv_tailoring import (
    CHANGE_LEFT_OUT,
    NO_PHOTO,
    NO_PHOTO_FILE,
    OVER_ONE_PAGE,
    REFUSED,
    UNTAILORED,
)
from applai.texts.draft.checks import INVALID_CITATION
from applai.texts.draft.judge import ANSWER_ISSUES
from applai.texts.form_reader import CHROME_NOT_CONNECTED as NOT_CONNECTED
from applai.watch.details import PageError, describe_offer, page_answered
from applai.watch.google import BOARD_RULE, UNTRUSTED_ONLY
from applai.watch.mail import CLIENT_ID_VARIABLE as MAIL_VAR
from applai.watch.mail import TOKEN_FILE

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=ZoneInfo("Europe/Paris"))


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_profile_without_cv_sources(tmp_path)
    return tmp_path


def _services(data_dir: Path, *rows: object) -> dict[str, list[dict[str, object]]]:
    if rows:
        engine = open_database(data_dir)
        with Session(engine) as s:
            s.add_all(rows)
            s.commit()
        engine.dispose()
    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend", clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get("/api/services")
    assert response.status_code == 200
    return response.json()


def _offer(slug: str, source: str, state: OfferState = OfferState.NEW, **kw: object) -> Offer:
    url = str(kw.pop("url", f"https://jobs.example.org/{source}/{slug}"))
    d: dict[str, object] = {"user_id": 1, "url": url, "title": "Data engineer"}
    return Offer(**d, company="Pivoine Analytics", source=source, state=state, **kw)


def _http(code: int, text: str = "") -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(lambda _: httpx2.Response(code, text=text)))


def test_sites_report_offer_counts_error_count_and_state(data_dir: Path):
    hw = (OfferState.NEW, OfferState.DESCRIBED, OfferState.SCREENED_OUT, OfferState.TRIAGED)
    rows = [_offer(f"hw-{i}", "alert_hellowork", st) for i, st in enumerate(hw)]
    wt_at = _utc(NOON - timedelta(minutes=10))
    rows += [
        _offer("wt-1", "alert_wttj", detail_error="HTTP 403"),
        _offer("wt-2", "alert_wttj", OfferState.DESCRIBED, detail_failed_at=wt_at),
        _offer("jt-1", "alert_custom", url="https://ecole.jobteaser.com/offers/1"),
        _offer("gg-1", "alert_google", OfferState.TRIAGED, board="Indeed"),
    ]
    sites = {row["id"]: row for row in _services(data_dir, *rows)["sites"]}
    h, w = sites["alert_hellowork"], sites["alert_wttj"]
    assert h["counts"] == {"new": 1, "described": 1, "screened_out": 1, "triaged": 1}
    assert (h["error_count"], h["state"]) == (0, "green")
    assert (w["error_count"], w["state"], w["last_error"]) == (1, "red", "HTTP 403")
    assert sites["alert_custom"]["how_read"] == "extension"
    assert sites["alert_google"]["boards"] == ["Indeed"]


def test_site_state_is_red_until_a_page_is_read_after_its_failure(data_dir: Path):
    engine = open_database(data_dir)
    fail_http, ok_http = _http(503), _http(200, "<main><p>Brindille.</p></main>")
    with Session(engine) as s:
        offers = [_offer(n, src) for n, src in (("red", "alert_hellowork"), ("ok", "alert_wttj"))]
        s.add_all(offers)
        s.flush()
        for o, fail_ago, read_ago in zip(offers, (1, 3), (None, 1), strict=True):
            with pytest.raises(PageError):
                describe_offer(s, o, data_dir, fail_http)
            failed_at = _utc(NOON - timedelta(hours=fail_ago))
            o.detail_failed_at = failed_at
            if read_ago is not None:
                describe_offer(s, o, data_dir, ok_http)
                assert o.detail_error is None and o.detail_failed_at == failed_at
                sc = StateChange
                q = select(sc).where(sc.offer_id == o.id, sc.to_state == OfferState.DESCRIBED)
                ch = s.scalar(q)
                assert ch is not None
                ch.changed_at = _utc(NOON - timedelta(hours=read_ago))
        s.commit()
    engine.dispose()

    sites = {row["id"]: row for row in _services(data_dir)["sites"]}
    assert [sites[k]["state"] for k in ("alert_hellowork", "alert_wttj")] == ["red", "green"]
    assert sites["alert_wttj"]["last_error_at"] is not None  # what failed stays shown


def test_unconnected_mailbox_and_unset_linkedin_mcp_are_red_with_what_to_do(data_dir: Path):
    old_at = _utc(NOON - timedelta(hours=2))
    t0, t1 = _utc(NOON - timedelta(minutes=10)), _utc(NOON - timedelta(minutes=8))
    old = _offer("old-1", "alert_hellowork", origin=OfferOrigin.OLD_WORKFLOW, updated_at=old_at)
    data = _services(data_dir, old, Scan(user_id=1, by_hand=False, started_at=t0, finished_at=t1))
    assert list(data.keys()) == ["sites", "agents", "mailbox", "applai"]
    mb, sites = data["mailbox"][0], {row["id"]: row for row in data["sites"]}
    assert mb["connected"] is False and mb["state"] == "red" and mb["hint"] == "mail_login"
    li = sites["alert_linkedin"]
    assert li["connected"] is False and li["state"] == "red" and li["hint"] == "connect_linkedin"
    assert sites["extension"]["state"] == "red" and sites["extension"]["hint"] == "set_extension_id"
    assert [r["state"] for r in data["applai"]] == ["green", "green", "green", "red"]
    assert data["applai"][-1]["connected"] is False and data["applai"][-1]["last_at"] is not None


def test_failed_triage_agent_run_is_red_and_sums_todays_cost(data_dir: Path):
    engine = open_database(data_dir)
    with Session(engine) as s:
        offer = _offer("triaged-1", "alert_wttj", OfferState.DESCRIBED)
        s.add(offer)
        s.flush()
        d: dict[str, object] = {"user_id": 1, "offer_id": offer.id, "agent": "triage"}
        for h, cost, out in ((24, 0.09, "ok"), (2, 0.012, "ok"), (0.2, None, "exit")):
            at = _utc(NOON - timedelta(hours=h))
            s.add(
                AgentRun(
                    **d,
                    model=TRIAGE_MODEL,
                    started_at=at,
                    duration_ms=300,
                    cost_usd=cost,
                    outcome=out,
                )
            )
        s.commit()
    engine.dispose()

    triage = _services(data_dir)["agents"][0]
    assert triage["id"] == "triage" and triage["model"] == TRIAGE_MODEL
    assert triage["state"] == "red" and triage["last_error"] == "exit"
    assert triage["cost_today_usd"] == pytest.approx(0.012) and triage["hint"] == "claude_login"


@pytest.mark.parametrize("status", [404, 410])
def test_offer_the_site_removed_leaves_its_site_and_the_extension_green(
    data_dir: Path, status: int
):
    """A page that answers 404 or 410 says the offer was taken down: the reader works."""
    gone_at = _utc(NOON - timedelta(hours=1))
    url = "https://ecole.jobteaser.com/offers/2"
    gone = _offer(
        "jt-2",
        "alert_jobteaser",
        OfferState.TRIAGED,
        url=url,
        detail_error=page_answered(status),
        page_failures=2,
        page_failed_at=gone_at,
        detail_failed_at=gone_at,
    )
    sites = {row["id"]: row for row in _services(data_dir, gone)["sites"]}
    assert sites["alert_jobteaser"]["state"] == "green"
    assert sites["alert_jobteaser"]["hint"] is None
    assert sites["extension"]["last_error"] is None


def test_the_extension_tells_its_latest_error_not_the_first_offers(data_dir: Path):
    """The error shown is the one of the date shown, whatever the order the offers are read in."""
    slugs = [("a", 5), ("b", 1), ("c", 3)]  # hours since each failure
    rows = [
        _offer(
            slug,
            "alert_jobteaser",
            url=f"https://ecole.jobteaser.com/offers/{slug}",
            detail_error=f"error {slug}",
            detail_failed_at=_utc(NOON - timedelta(hours=ago)),
        )
        for slug, ago in slugs
    ]
    sites = {row["id"]: row for row in _services(data_dir, *rows)["sites"]}
    for row in (sites["extension"], sites["alert_jobteaser"]):
        assert (row["last_error"], row["last_error_at"]) == ("error b", "2026-11-20T10:00:00Z")


def test_an_error_keeps_its_own_date_when_another_offer_failed_later_then_was_read(data_dir: Path):
    """A read clears an offer's error but keeps the date of its failure."""
    base = "https://ecole.jobteaser.com/offers"
    still = _offer("a", "alert_jobteaser", url=f"{base}/a", detail_error="error a")
    still.detail_failed_at = _utc(NOON - timedelta(hours=5))
    read = _offer("b", "alert_jobteaser", url=f"{base}/b")
    read.detail_failed_at = _utc(NOON - timedelta(hours=2))
    read.closed_checked_at = _utc(NOON - timedelta(hours=1))
    sites = {row["id"]: row for row in _services(data_dir, still, read)["sites"]}
    for row in (sites["extension"], sites["alert_jobteaser"]):
        assert (row["last_error"], row["last_error_at"]) == ("error a", "2026-11-20T06:00:00Z")
    assert sites["alert_jobteaser"]["state"] == "green"  # read since the last failure


def test_an_offer_only_on_untrusted_boards_is_no_failure_of_google_nor_the_extension(
    data_dir: Path,
):
    """Its page was read, and the board rule set it aside: nothing to repair."""
    failed_at = _utc(NOON - timedelta(hours=1))
    aside = _offer(
        "gg-2",
        "alert_google",
        OfferState.SCREENED_OUT,
        url="https://www.google.com/search?htidocid=abc123",
        screened_rule=BOARD_RULE,
        detail_error=UNTRUSTED_ONLY,
        page_failures=1,
        page_failed_at=failed_at,
        detail_failed_at=failed_at,
    )
    sites = {row["id"]: row for row in _services(data_dir, aside)["sites"]}
    assert (sites["alert_google"]["state"], sites["alert_google"]["last_error"]) == ("green", None)
    assert (sites["extension"]["last_error"], sites["extension"]["last_error_at"]) == (None, None)


def test_a_page_read_again_after_its_failure_turns_its_site_and_the_extension_green(
    data_dir: Path,
):
    """A closed check that reads the page is a read: the light stops being red."""
    (data_dir / "settings.yaml").write_text("extension_id: kfbcmpgnoaljdhiekfbcmpgnoaljdhie\n")
    engine = open_database(data_dir)
    url = "https://ecole.jobteaser.com/offers/3"
    with Session(engine) as s:
        offer = _offer("jt-3", "alert_jobteaser", OfferState.TRIAGED, url=url)
        s.add(offer)
        s.flush()
        failed_in_browser(s, offer, page_answered(200), _utc(NOON - timedelta(hours=3)))
        read_in_browser(s, offer, "<main><p>Missions.</p></main>", _utc(NOON - timedelta(hours=1)))
        s.commit()
    engine.dispose()

    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend", clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        _poll(client, "/api/browser/pages", ".".join(map(str, shipped_extension_version())))
        sites = {row["id"]: row for row in client.get("/api/services").json()["sites"]}
    assert (sites["alert_jobteaser"]["state"], sites["extension"]["state"]) == ("green", "green")


GREENHOUSE = "https://job-boards.greenhouse.io/pivoine/jobs/41"
WORKABLE = "https://apply.workable.com/pivoine/j/A1B2C3"


@pytest.mark.parametrize(
    ("urls", "hint"),
    [
        ([GREENHOUSE], "ats_api"),
        ([WORKABLE], "ats_api_extension"),
        (["https://www.google.com/search?htidocid=abc123"], "ats_api_extension"),
        ([GREENHOUSE, WORKABLE], "ats_api"),
    ],
)
def test_an_ats_api_failure_names_retriage_only_when_it_asks_the_api_again(
    data_dir: Path, urls: list[str], hint: str
):
    failed = {"detail_error": "the offer's API gave no text", "detail_failed_at": _utc(NOON)}
    rows = [_offer("", "alert_custom", OfferState.TRIAGED, url=url, **failed) for url in urls]
    sites = {row["id"]: row for row in _services(data_dir, *rows)["sites"]}
    assert (sites["alert_custom"]["state"], sites["alert_custom"]["hint"]) == ("red", hint)
    sentences = [_messages(language)[f"settings.hint.{hint}"] for language in ("fr", "en")]
    assert ["applai retriage" in sentence for sentence in sentences] == [hint == "ats_api"] * 2


def _mail_setup(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(MAIL_VAR, "client-id-example")
    (data_dir / TOKEN_FILE).write_text(json.dumps({"Account": {"home_account_id": "example"}}))


def _scans(failed_hours_ago: float, ok_hours_ago: float) -> list[Scan]:
    """A scan whose Outlook step failed and a clean one, each ended at its hour."""
    error = ["Outlook could not be read."]
    return [
        Scan(user_id=1, by_hand=False, started_at=at, finished_at=at, errors=errs)
        for at, errs in (
            (_utc(NOON - timedelta(hours=failed_hours_ago)), error),
            (_utc(NOON - timedelta(hours=ok_hours_ago)), []),
        )
    ]


@pytest.mark.parametrize(("failed", "ok", "state"), [(3, 1, "green"), (1, 3, "red")])
def test_the_mailbox_and_the_scan_are_green_once_a_scan_succeeds_after_their_failure(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, failed: float, ok: float, state: str
):
    _mail_setup(data_dir, monkeypatch)
    data = _services(data_dir, *_scans(failed, ok))
    scan = next(row for row in data["applai"] if row["id"] == "scan")
    for row in (data["mailbox"][0], scan):
        assert row["state"] == state
        assert row["last_error"] == "Outlook could not be read."
        assert row["last_error_at"] is not None


@pytest.mark.parametrize(("failed", "ok", "state"), [(3, 1, "green"), (1, 3, "red")])
def test_an_agent_is_green_once_a_run_succeeds_after_its_failure(
    data_dir: Path, failed: float, ok: float, state: str
):
    row = _runs(data_dir, ("review", failed, "exit"), ("review", ok, "ok"))["review"]
    assert (row["state"], row["last_error"]) == (state, "exit")
    assert row["last_error_at"] is not None


def _runs(data_dir: Path, *runs: tuple[str, float, str]) -> dict[str, dict[str, object]]:
    """The agents' rows after runs of (agent, hours ago, outcome)."""
    engine = open_database(data_dir)
    with Session(engine) as s:
        offer = _offer("run-1", "alert_wttj", OfferState.ACCEPTED)
        s.add(offer)
        s.flush()
        for agent, hours, outcome in runs:
            at = _utc(NOON - timedelta(hours=hours))
            d: dict[str, object] = {"user_id": 1, "offer_id": offer.id, "agent": agent}
            s.add(
                AgentRun(**d, model=TRIAGE_MODEL, started_at=at, duration_ms=300, outcome=outcome)
            )
        s.commit()
    engine.dispose()
    return {str(row["id"]): row for row in _services(data_dir)["agents"]}


@pytest.mark.parametrize("outcome", ["no_form", "sign_in", "captcha"])
def test_a_form_reader_that_found_no_form_or_a_sign_in_is_no_failure(data_dir: Path, outcome: str):
    """The agent read the page; what the page holds is the application's, not the agent's."""
    reader = _runs(data_dir, ("form_reader", 96, "ok"), ("form_reader", 90, outcome))["form_reader"]
    assert (reader["state"], reader["hint"], reader["last_error"]) == ("green", None, None)


@pytest.mark.parametrize(
    "runs",
    [
        [("cv_tailoring", 5, "ok"), ("cv_tailoring", 2, f"{REFUSED}: intro: too long")],
        [("cv_tailoring", 2, f"{REFUSED}: intro: too long")],
    ],
)
def test_a_cv_tailoring_run_code_refused_a_part_of_keeps_the_agent_green(
    data_dir: Path, runs: list[tuple[str, float, str]]
):
    """Claude answered and code kept the rest: the run worked, the login is not at fault."""
    row = _runs(data_dir, *runs)["cv_tailoring"]
    assert (row["state"], row["hint"], row["last_error"]) == ("green", None, None)


def test_a_cv_tailoring_run_that_failed_after_a_refused_one_is_red(data_dir: Path):
    runs = (
        ("cv_tailoring", 5, f"{REFUSED}: intro: too long"),
        ("cv_tailoring", 2, "schema_mismatch"),
    )
    row = _runs(data_dir, *runs)["cv_tailoring"]
    assert (row["state"], row["hint"], row["last_error"]) == (
        "red",
        "claude_login",
        "schema_mismatch",
    )


@pytest.mark.parametrize(
    ("triage_ago", "state"),
    [(2, "green"), (95, "red")],  # after the limit, or before it
)
def test_claudes_usage_limit_ends_with_any_agents_later_success(
    data_dir: Path, triage_ago: float, state: str
):
    """The limit is Claude's: a later run of another agent that succeeds says Claude is back."""
    runs = (("review", 96, "ok"), ("review", 90, "rate_limit"), ("triage", triage_ago, "ok"))
    assert _runs(data_dir, *runs)["review"]["state"] == state


def test_drafting_refused_for_its_citations_is_not_told_to_check_the_claude_login(data_dir: Path):
    engine = open_database(data_dir)
    with Session(engine) as s:
        offer = _offer("drafted-1", "alert_wttj", OfferState.ACCEPTED)
        s.add(offer)
        s.flush()
        for agent, outcome in (("drafting", INVALID_CITATION), ("triage", "exit")):
            at = _utc(NOON - timedelta(hours=1))
            d: dict[str, object] = {"user_id": 1, "offer_id": offer.id, "agent": agent}
            s.add(
                AgentRun(**d, model=TRIAGE_MODEL, started_at=at, duration_ms=300, outcome=outcome)
            )
        s.commit()
    engine.dispose()

    agents = {row["id"]: row for row in _services(data_dir)["agents"]}
    drafting, triage = agents["drafting"], agents["triage"]
    assert drafting["state"] == "red" and drafting["hint"] == "invalid_citation"
    assert triage["hint"] == "claude_login"


def test_a_running_or_interrupted_run_leaves_its_agent_green(data_dir: Path):
    """Neither says anything of Claude's health: a stopped applAI is not a failed login."""
    engine = open_database(data_dir)
    with Session(engine) as s:
        offer = _offer("drafted-2", "alert_wttj", OfferState.ACCEPTED)
        s.add(offer)
        s.flush()
        d: dict[str, object] = {"user_id": 1, "offer_id": offer.id, "agent": "drafting"}
        for hours, outcome in ((3, "ok"), (2, "interrupted"), (1, "running")):
            at = _utc(NOON - timedelta(hours=hours))
            s.add(AgentRun(**d, model="claude-opus-5-5", started_at=at, duration_ms=0,
                           outcome=outcome))  # fmt: skip
        s.commit()
    engine.dispose()

    drafting = {row["id"]: row for row in _services(data_dir)["agents"]}["drafting"]
    assert (drafting["state"], drafting["last_error"], drafting["hint"]) == ("green", None, None)


def _chrome_runs(data_dir: Path, *runs: tuple[str, float, str]) -> list[dict[str, object]]:
    """The agents' rows once these runs (agent, hours ago, outcome) ended; each call adds a run."""
    engine = open_database(data_dir)
    with Session(engine) as s:
        offer = _offer(f"chrome-{len(runs)}-{runs[0][1]}", "alert_wttj", OfferState.ACCEPTED)
        s.add(offer)
        s.flush()
        for agent, hours, outcome in runs:
            at = _utc(NOON - timedelta(hours=hours))
            d: dict[str, object] = {"user_id": 1, "offer_id": offer.id, "agent": agent}
            s.add(AgentRun(**d, model="claude-sonnet-5-5", started_at=at, duration_ms=300,
                           outcome=outcome))  # fmt: skip
        s.commit()
    engine.dispose()
    return _services(data_dir)["agents"]


def test_claude_in_chrome_is_broken_with_what_to_do_until_a_chrome_agent_run_succeeds(
    data_dir: Path,
):
    """A triage run that works says nothing of Chrome: only a run in Chrome clears it."""
    agents = _chrome_runs(data_dir, ("form_reader", 5, "ok"), ("form_reader", 3, NOT_CONNECTED),
                          ("triage", 1, "ok"))  # fmt: skip
    chrome = {row["id"]: row for row in agents}["claude_in_chrome"]
    assert (chrome["state"], chrome["hint"]) == ("red", "reconnect_chrome")
    assert chrome["last_error_at"] is not None
    # The agent that failed is not told to check the Claude login: Claude answered.
    assert {row["id"]: row for row in agents}["form_reader"]["hint"] == "reconnect_chrome"

    agents = _chrome_runs(data_dir, ("form_reader", 0.5, "running"))
    assert {row["id"]: row for row in agents}["claude_in_chrome"]["state"] == "red"

    agents = _chrome_runs(data_dir, ("form_reader", 0.2, "ok"))
    chrome = {row["id"]: row for row in agents}["claude_in_chrome"]
    assert (chrome["state"], chrome["hint"]) == ("green", None)


@pytest.mark.parametrize("outcome", ["moved_on", "stopped"])
def test_a_fill_run_whose_application_moved_on_leaves_the_form_filler_green(
    data_dir: Path, outcome: str
):
    """The candidate sent it, or took it over, while it filled: the agent did nothing wrong."""
    agents = _chrome_runs(data_dir, ("form_filler", 5, "ok"), ("form_filler", 1, outcome))
    filler = {row["id"]: row for row in agents}["form_filler"]
    assert (filler["state"], filler["last_error"], filler["hint"]) == ("green", None, None)


def test_claude_in_chrome_is_listed_only_once_an_agent_ran_in_it(data_dir: Path):
    agents = _chrome_runs(data_dir, ("triage", 1, NOT_CONNECTED))
    assert "claude_in_chrome" not in [row["id"] for row in agents]


def _messages(language: str) -> dict[str, str]:
    locales = Path(__file__).parents[1] / "frontend" / "src" / "locales"
    return json.loads((locales / f"{language}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("language", ["fr", "en"])
def test_every_hint_the_api_can_send_has_a_sentence_in_the_page(language: str):
    messages = _messages(language)
    assert [h for h in get_args(Hint) if f"settings.hint.{h}" not in messages] == []


@pytest.mark.parametrize("language", ["fr", "en"])
def test_every_agent_has_a_name_in_the_page(language: str):
    """A new agent's id would show as it is: each AGENT, *_AGENT or JUDGE constant needs a name."""
    found = pkgutil.walk_packages(applai.__path__, "applai.")
    modules = [importlib.import_module(m.name) for m in found if not m.name.endswith("__main__")]
    agents = {
        value
        for module in modules
        for key, value in vars(module).items()
        if re.fullmatch(r"(\w+_)?AGENT|JUDGE", key) and re.fullmatch(r"[a-z_]+", str(value))
    }
    assert "drafting_judge" in agents
    messages = _messages(language)
    assert sorted(a for a in agents if f"settings.service.{a}" not in messages) == []
    assert "settings.service.claude_in_chrome" in messages


@pytest.mark.parametrize("language", ["fr", "en"])
def test_every_code_the_server_records_has_a_sentence_in_the_page(language: str):
    extension = ("not_allowed", "not_loaded", "not_filled", "not_turned", "sign_in_needed")
    codes = [f"fill_{r}" for r in (*extension, "no_screenshot")]  # still on older applications
    codes += [f"send_{r}" for r in get_args(SendReason.__value__)]
    codes += ["page_not_ours", "page_http", "page_not_read", "page_no_form", "required_empty"]
    codes += [LETTER_MISSING, CV_MISSING, UNFILLED, CV_OTHER_DAY]
    codes += ["linkedin_waiting", "linkedin_no_link", "jobteaser_waiting", "jobteaser_no_link"]
    codes += ["google_waiting", "wttj_waiting"]
    codes += [CHANGE_LEFT_OUT, UNTAILORED, OVER_ONE_PAGE, NO_PHOTO, NO_PHOTO_FILE.split(":")[0]]
    codes += [NOT_JUDGED, "judge_sentence", "judge_unsupported"]
    codes += [f"judge_answer.{reason}" for reason in ANSWER_ISSUES]
    codes += [f"interrupted_{stage}" for stage in ("drafting", "filling", "review")]
    messages = _messages(language)
    assert [c for c in codes if f"message.{c}" not in messages] == []


def test_the_french_sentences_say_vous_and_the_glossary_s_words():
    """A setting's technical name stays only in parentheses, after plain words."""
    words, bare = r"\b(Choisis|scans?|workflow)\b", r"(?<![(\w])(APPLAI_\w+|extension_id)"
    wrong = re.compile(f"{words}|{bare}", re.IGNORECASE)
    assert [k for k, v in _messages("fr").items() if wrong.search(v)] == []


def _ext_row(client: TestClient) -> dict[str, object]:
    response = client.get("/api/services")
    assert response.status_code == 200
    return next(row for row in response.json()["sites"] if row["id"] == "extension")


def _poll(client: TestClient, path: str, version: str | None = None) -> None:
    headers = {"X-ApplAI-Extension": version} if version is not None else {}
    assert client.get(path, headers=headers).status_code == 200


def test_outdated_or_missing_extension_version_is_orange_with_reload_hint(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from applai.chrome import extension

    monkeypatch.setenv("APPLAI_EXTENSION_DIR", str(tmp_path))
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"version": "0.10.0"}), encoding="utf-8")
    monkeypatch.setattr(extension, "EXTENSION_DIR", tmp_path)
    (data_dir / "settings.yaml").write_text("extension_id: kfbcmpgnoaljdhiekfbcmpgnoaljdhie\n")

    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend", clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        # Never polled yet: red + reload_extension (unchanged).
        assert (_ext_row(client)["state"], _ext_row(client)["hint"]) == ("red", "reload_extension")

        # Older version (numeric semver: 0.9.0 < 0.10.0) -> orange + reload_extension.
        _poll(client, "/api/browser/pages", "0.9.0")
        row = _ext_row(client)
        assert (row["state"], row["hint"], row["connected"]) == ("orange", "reload_extension", True)

        # Missing header counts as outdated -> orange + reload_extension.
        _poll(client, "/api/browser/pages")
        row = _ext_row(client)
        assert (row["state"], row["hint"], row["connected"]) == ("orange", "reload_extension", True)

        # Current version -> usual green status; /api/browser/status never overwrites it.
        _poll(client, "/api/browser/pages", "0.10.0")
        _poll(client, "/api/browser/status")
        row = _ext_row(client)
        assert (row["state"], row["hint"], row["connected"]) == ("green", None, True)

        # Reloaded extension hitting another extension route updates the version immediately.
        _poll(client, "/api/browser/pages", "0.2.0")
        assert _ext_row(client)["state"] == "orange"
        _poll(client, "/api/browser/locks", "0.10.0")
        assert (_ext_row(client)["state"], _ext_row(client)["hint"]) == ("green", None)


def test_outdated_extension_with_site_failure_stays_red_with_reload_hint(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("APPLAI_EXTENSION_DIR", str(tmp_path))
    (data_dir / "settings.yaml").write_text("extension_id: kfbcmpgnoaljdhiekfbcmpgnoaljdhie\n")
    failed = _offer(
        "jt-fail",
        "alert_jobteaser",
        url="https://ecole.jobteaser.com/offers/99",
        detail_error="HTTP 403",
        page_failed_at=_utc(NOON - timedelta(minutes=5)),
    )
    engine = open_database(data_dir)
    with Session(engine) as s:
        s.add(failed)
        s.commit()
    engine.dispose()

    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend", clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        _poll(client, "/api/browser/pages", "0.2.0")
        row = _ext_row(client)
        assert (row["state"], row["hint"], row["connected"]) == ("red", "reload_extension", True)


def _extension_row_after_poll(
    data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, polled: str | None
) -> dict[str, object]:
    """The extension's row once it polled with `polled` (never, when None); 0.10.0 is shipped."""
    from applai.chrome import extension

    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"version": "0.10.0"}), encoding="utf-8")
    monkeypatch.setattr(extension, "EXTENSION_DIR", tmp_path)
    (data_dir / "settings.yaml").write_text("extension_id: kfbcmpgnoaljdhiekfbcmpgnoaljdhie\n")
    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend", clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        if polled is not None:
            _poll(client, "/api/browser/pages", polled)
        return _ext_row(client)


def test_outdated_extension_with_no_folder_named_is_orange_with_the_set_extension_dir_hint(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.delenv("APPLAI_EXTENSION_DIR", raising=False)

    row = _extension_row_after_poll(data_dir, tmp_path, monkeypatch, "0.9.0")

    assert (row["state"], row["hint"], row["connected"]) == ("orange", "set_extension_dir", True)


def test_up_to_date_extension_with_no_folder_named_is_green_without_a_hint(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.delenv("APPLAI_EXTENSION_DIR", raising=False)

    row = _extension_row_after_poll(data_dir, tmp_path, monkeypatch, "0.10.0")

    assert (row["state"], row["hint"], row["connected"]) == ("green", None, True)


def test_extension_not_connected_keeps_the_reload_hint_whatever_the_folder(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.delenv("APPLAI_EXTENSION_DIR", raising=False)

    row = _extension_row_after_poll(data_dir, tmp_path, monkeypatch, None)

    assert (row["state"], row["hint"], row["connected"]) == ("red", "reload_extension", False)
