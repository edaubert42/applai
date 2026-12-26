"""A LinkedIn search the public page refuses twice, run with the candidate's account (#1423): the
real app, the real database and the fictional MCP server; only LinkedIn's public pages and Triage's
answers are fixtures."""

import threading
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from linkedin_fakes import (
    AI,
    AI_QUERY,
    AUTHWALL,
    DATA,
    DATA_QUERY,
    EMPTY,
    SIGN_IN,
    Answer,
    FictionalServer,
    LinkedIn,
    card,
    results,
    write_searches,
)
from scan_setup import NOON, Clock, scanner_of, seed_rows
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.app import create_app
from applai.models import LinkedInRead, LinkedInSearch, LinkedInStop, Offer, Scan
from applai.pipeline import linkedin_search
from applai.profile import load_profile
from applai.watch.account.linkedin_search import account_search
from applai.watch.linkedin import COMMAND_VARIABLE, LinkedInServer

A, B, C = 4100000001, 4100000002, 4100000003
REFUSED = httpx2.Response(429)
NOTHING = httpx2.Response(200, text=EMPTY)
TEN = timedelta(seconds=10)
UTC_NOON = datetime(2026, 11, 20, 11, 0)
JOB = {"sections": {"job_posting": "Lu avec le compte."}}
ACCOUNT = "linkedin_search_account:"
BEFORE = "AI Engineer OR AI Developer Paris\n25 résultats\nCréer une alerte\n\n"
BETWEEN = "Ces résultats sont-ils utiles ?\nVos retours améliorent la recherche.\n\n"
AFTER = """1\n2\nSuivant\n\nÀ propos\nAccessibilité\nLinkedIn Corporation © 2026

Pivoine Analytics\n\nAI Engineer\n\nParis · il y a 2 heures · 12 candidats\n
Temps plein\nPostuler\nÀ propos de l'offre\nPivoine Analytics recrute.\nPython et SQL."""

type Tick = Callable[..., None]


def _result(title: str, company: str, again: str | None = None) -> str:
    """One result as the account's page lays it out: its title twice, its company, its place."""
    return f"{title}\n{again or title}\n\n{company}\n\nParis, France (Hybride)\nil y a 2 heures\n\n"


def _found(*jobs: int, text: str | None = None) -> dict[str, Any]:
    """What search_jobs returns: these offers, each of another company."""
    shown = "".join(_result("AI Engineer", f"Maison {job}") for job in jobs)
    page = BEFORE + shown + AFTER if text is None else text
    return {"sections": {"search_results": page}, "job_ids": [str(job) for job in jobs]}


@pytest.fixture
def clock() -> Clock:
    return Clock(NOON)


@pytest.fixture
def linkedin(clock: Clock) -> LinkedIn:
    return LinkedIn(clock)


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_searches(tmp_path, AI)
    done = datetime(2026, 11, 20, 9, 31)  # the last slot's, in UTC: none starts with the app
    seed_rows(tmp_path, Scan(user_id=1, by_hand=False, started_at=done, finished_at=done))
    return tmp_path


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FictionalServer:
    server = FictionalServer(tmp_path)
    server.serve({"search": _found(A, B)})
    monkeypatch.setenv(COMMAND_VARIABLE, server.command)
    return server


@pytest.fixture
def client(data_dir: Path, linkedin: LinkedIn, clock: Clock) -> Iterator[TestClient]:
    none = data_dir / "none"
    app = create_app(data_dir, frontend_dir=none, watch=linkedin.watch, clock=clock)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


@pytest.fixture
def cancel() -> threading.Event:
    return threading.Event()


@pytest.fixture
def tick(
    engine: Engine, data_dir: Path, linkedin: LinkedIn, clock: Clock, cancel: threading.Event
) -> Tick:
    """What applAI's schedule runs, once per answer of the public page, an hour later each time;
    it keeps nothing in memory, as if applAI had restarted."""

    def run(*answers: Answer) -> None:
        for answer in answers:
            linkedin.answers = [answer]
            linkedin_search.tick(engine, data_dir, linkedin.watch, clock, cancel)
            clock.now = clock.now.replace(minute=0, second=0) + timedelta(hours=1)

    return run


def _offers(engine: Engine) -> dict[int, Offer]:
    with Session(engine) as session:
        return {int(o.url.rsplit("/", 1)[-1]): o for o in session.scalars(select(Offer))}


def _row(engine: Engine, query: str = AI_QUERY) -> LinkedInSearch:
    with Session(engine) as session:
        return session.scalars(select(LinkedInSearch).where(LinkedInSearch.query == query)).one()


def _errors(engine: Engine) -> list[str]:
    with Session(engine) as session:
        scan = session.scalars(select(Scan).order_by(Scan.id.desc())).first()
        assert scan is not None
        return [error for error in scan.errors if not error.startswith("Outlook")]


def _reads(engine: Engine) -> list[datetime]:
    with Session(engine) as session:
        return list(session.scalars(select(LinkedInRead.read_at).order_by(LinkedInRead.id)))


def _searches(server: FictionalServer) -> int:
    return [call["tool"] for call in server.calls()].count("search_jobs")


def _seed(engine: Engine, count: int, at: datetime, offer_id: int | None = None) -> None:
    """Calls to the account made from at on, for an offer or, without one, for a search."""
    with Session(engine) as session, session.begin():
        rows = (
            LinkedInRead(user_id=1, offer_id=offer_id, read_at=at + n * TEN) for n in range(count)
        )
        session.add_all(rows)


def _an_offer(engine: Engine, url: str = "https://jobs.example.org/0") -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=url, title="AI Engineer", company="Cèdre")
        session.add(offer)
        session.flush()
        return offer.id


def test_the_second_refusal_in_a_row_and_each_later_one_run_the_search_with_the_account(
    engine: Engine, linkedin: LinkedIn, server: FictionalServer, tick: Tick
):
    tick(REFUSED)
    assert (server.starts(), _row(engine).refusals) == ([], 1)

    tick(REFUSED)
    asked = {
        "keywords": "AI Engineer OR AI Developer Paris",
        "date_posted": "past_24_hours",
        "max_pages": 1,
    }
    assert server.calls() == [{"tool": "search_jobs", "arguments": asked}]

    tick(REFUSED)
    assert _searches(server) == 2

    tick(NOTHING, results(card(C)), REFUSED)
    assert (_searches(server), _row(engine).refusals) == (2, 1)
    tick(REFUSED)
    assert _searches(server) == 3
    assert len(linkedin.requests) == 7  # the public page first, each time


@pytest.mark.parametrize("page", [AUTHWALL, httpx2.Response(200, text=SIGN_IN)])
def test_a_sign_in_page_counts_as_a_refusal(server: FictionalServer, tick: Tick, page: Answer):
    tick(page, page)
    assert _searches(server) == 1


def test_a_page_that_does_not_load_neither_counts_nor_resets_nor_starts_the_account(
    engine: Engine, server: FictionalServer, tick: Tick
):
    offline = httpx2.ConnectError("offline")
    tick(offline, offline, REFUSED, offline)
    assert (server.starts(), _row(engine).refusals) == ([], 1)
    tick(REFUSED)
    assert _searches(server) == 1
    tick(offline)
    assert (_searches(server), _row(engine).refusals) == (1, 2)
    assert _row(engine).error == "linkedin_search_not_loaded:17:00"


def test_the_refusals_are_those_of_one_search(
    data_dir: Path, engine: Engine, server: FictionalServer, tick: Tick
):
    write_searches(data_dir, AI, DATA)
    tick(REFUSED, REFUSED)
    assert (_row(engine).refusals, _row(engine, DATA_QUERY).refusals) == (1, 1)
    assert server.starts() == []


def test_the_offers_found_follow_the_public_searchs_path_then_are_read(
    data_dir: Path, engine: Engine, linkedin: LinkedIn, server: FictionalServer, tick: Tick
):
    write_searches(data_dir, AI, words=["AI"])
    excluded = load_profile(data_dir).triage.exclude_title_words[0]
    shown = [("AI Engineer", "Maison"), ("Florist", "Iris"), (f"AI {excluded}", "Lys")]
    text = BEFORE + "".join(_result(*offer) for offer in shown) + AFTER
    server.serve({"search": _found(A, B, C, text=text)})

    tick(REFUSED, REFUSED)

    offers = _offers(engine)
    assert {job: offer.state for job, offer in offers.items()} == {A: "triaged", C: "screened_out"}
    found = offers[A]
    assert (found.source, found.location) == ("search_linkedin", "Paris, France (Hybride)")
    assert found.received_at == UTC_NOON + timedelta(hours=1)
    assert [job for job, _ in linkedin.views] == [A]  # from its public page first

    tick(results(card(A, company="Maison"), card(C + 1, "AI Developer")))
    assert list(_offers(engine)) == [A, C, C + 1]  # an offer both find is added once


def test_each_offer_gets_its_own_title_and_company(
    engine: Engine, server: FictionalServer, tick: Tick
):
    text = (
        BEFORE
        + _result("AI Engineer", "Pivoine Analytics", "AI Engineer with verification")
        + _result("AI Engineer", "AI Engineer Studio")
        + BETWEEN
        + _result("AI Developer", "Cèdre", "AI Developer avec vérification")
        + AFTER
    )
    server.serve({"search": _found(A, B, C, text=text)})

    tick(REFUSED, REFUSED)

    assert {job: (offer.title, offer.company) for job, offer in _offers(engine).items()} == {
        A: ("AI Engineer", "Pivoine Analytics"),
        B: ("AI Engineer", "AI Engineer Studio"),
        C: ("AI Developer", "Cèdre"),
    }


ONCE = "AI Developer\nCèdre\nParis\n\n"  # a title written once: which line it is cannot be told


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (_found(A, B, text=BEFORE + _result("AI Engineer", "Maison") + ONCE + AFTER),
         "linkedin_search_titles:1:2"),
        (_found(A, text=_result("AI Engineer", "Maison") * 2), "linkedin_search_titles:2:1"),
        ({"sections": {}, "job_ids": [str(A)]}, "linkedin_search_unreadable"),
        ({"sections": {"search_results": BEFORE}}, "linkedin_search_unreadable"),
        (_found(text=" "), "linkedin_search_unreadable"),
        (_found() | {"section_errors": {"search_results": {"error_type": "x"}}},
         "linkedin_search_unreadable"),
        (_found(A) | {"job_ids": ["../feed"]}, "linkedin_search_unreadable"),
        ([], "linkedin_search_unreadable"),
        ("Update available: 4.31.0 is out.", "linkedin_not_json"),
        ({"_error_code": "network"}, "linkedin_not_read"),
        ({"_error_code": "network", "_until": "/never"}, "linkedin_timeout"),
        ("no command", "linkedin_not_set"),
        ("absent command", "linkedin_not_started"),
    ],
)  # fmt: skip
def test_an_account_that_gives_no_offers_says_why_and_the_public_page_is_asked_again(
    engine: Engine,
    linkedin: LinkedIn,
    server: FictionalServer,
    client: TestClient,
    tick: Tick,
    monkeypatch: pytest.MonkeyPatch,
    answer: Any,
    why: str,
):
    server.serve({"search": answer})
    commands = {"no command": "", "absent command": "/absent-server"}
    monkeypatch.setenv(COMMAND_VARIABLE, commands.get(str(answer), server.command))
    if why == "linkedin_timeout":
        monkeypatch.setattr(LinkedInServer.__init__, "__defaults__", (2.0,))

    tick(REFUSED, REFUSED)

    row = _row(engine)
    refusals = [f"linkedin_search_refused:429:{at}" for at in ("12:00", "13:00")]
    assert (row.error, row.account_error) == (refusals[1], ACCOUNT + why)
    errors = client.get("/api/scan").json()["last_scan"]["errors"]
    assert errors == [*refusals, ACCOUNT + why]
    assert (_offers(engine), row.read_at) == ({}, None)
    assert len(_reads(engine)) == (0 if why == "linkedin_not_set" else 1)

    linkedin.clock.now -= timedelta(minutes=1)
    tick(REFUSED)
    assert len(linkedin.requests) == 2  # not before its hour
    tick(results(card(C)))
    assert linkedin.asked()[-1] == (AI_QUERY, "r86400")
    row = _row(engine)
    assert (row.refusals, row.error, row.account_error) == (0, None, None)
    assert _errors(engine) == refusals  # they say when; the account's error is over
    assert list(_offers(engine)) == [C]


def test_an_answer_with_no_offer_is_read_without_the_accounts_error(
    engine: Engine, server: FictionalServer, tick: Tick
):
    server.serve({"search": _found()})
    tick(REFUSED, REFUSED)
    row = _row(engine)
    assert (row.read_at, row.account_error) == (UTC_NOON + timedelta(hours=1), None)


@pytest.mark.parametrize(
    ("page", "kind"),
    [(REFUSED, "refused"), (AUTHWALL, "no_list")],
)
def test_a_search_the_account_answered_is_read_and_keeps_the_refusal_until_the_page_answers(
    engine: Engine,
    linkedin: LinkedIn,
    server: FictionalServer,
    client: TestClient,
    tick: Tick,
    page: Answer,
    kind: str,
):
    at = "429:" if kind == "refused" else ""
    tick(page, page)

    first, second = f"linkedin_search_{kind}:{at}12:00", f"linkedin_search_{kind}_account:{at}13:00"
    row = _row(engine)
    assert (row.read_at, row.error) == (UTC_NOON + timedelta(hours=1), second)
    assert client.get("/api/scan").json()["last_scan"]["errors"] == [first, second]

    server.serve({"search": "not JSON"})
    tick(page)  # the account fails: the refusal no longer says it took over
    row, third = _row(engine), f"linkedin_search_{kind}:{at}14:00"
    assert (row.error, row.account_error) == (third, f"{ACCOUNT}linkedin_not_json")
    assert row.read_at == UTC_NOON + timedelta(hours=1)
    assert _errors(engine) == [first, second, third, f"{ACCOUNT}linkedin_not_json"]

    server.serve({"search": _found(A, B)})
    tick(page)  # it answers again: its error is over
    assert _row(engine).account_error is None
    assert _errors(engine) == [first, second, third, second.replace("13:00", "15:00")]

    tick(NOTHING)
    assert linkedin.asked()[-1][1] == "r7200"  # since the account's search, 2 hours at least
    assert (_row(engine).error, _row(engine).refusals) == (None, 0)


def test_a_full_page_stays_told_when_the_account_answers(
    engine: Engine, server: FictionalServer, tick: Tick
):
    cards = [card(4200000000 + n, "AI Engineer", f"Lys {n}") for n in range(60)]
    tick(results(*cards), REFUSED, REFUSED)
    assert _searches(server) == 1
    assert f"linkedin_search_full:{AI_QUERY}" in _errors(engine)


@pytest.mark.parametrize("fails", [False, True])
def test_no_11th_search_in_a_utc_day_failed_ones_counted(
    engine: Engine, linkedin: LinkedIn, server: FictionalServer, tick: Tick, fails: bool
):
    server.serve({} if fails else {"search": _found()})
    _seed(engine, 10, UTC_NOON - timedelta(days=1))
    _seed(engine, 9, UTC_NOON.replace(hour=0))

    tick(REFUSED, REFUSED)
    assert _searches(server) == 1
    tick(REFUSED, REFUSED)

    limit = f"{ACCOUNT}linkedin_search_limit:10"
    assert (_searches(server), _row(engine).account_error) == (1, limit)
    assert _errors(engine).count(limit) == 1  # said once
    linkedin.clock.now = NOON + timedelta(days=3)  # Monday
    tick(REFUSED)
    assert (_searches(server), limit in _errors(engine)) == (2, False)


@pytest.mark.parametrize("before", [49, 50])
def test_a_search_counts_in_the_50_calls_of_the_day_and_none_runs_once_they_are_made(
    engine: Engine, linkedin: LinkedIn, server: FictionalServer, client: TestClient, tick: Tick,
    before: int,
):  # fmt: skip
    _seed(engine, before, UTC_NOON.replace(hour=0), _an_offer(engine))
    linkedin.offers = {A: REFUSED, B: REFUSED}

    tick(REFUSED, REFUSED)

    assert [call["tool"] for call in server.calls()] == ["search_jobs"] * (50 - before)
    assert client.get("/api/scan").json()["linkedin_reads_today"] == 50
    limit = f"{ACCOUNT}linkedin_limit"
    assert (_row(engine).account_error == limit, limit in _errors(engine)) == (before == 50,) * 2


def test_10_seconds_pass_between_a_read_a_search_and_the_next_read(
    engine: Engine, linkedin: LinkedIn, server: FictionalServer, tick: Tick
):
    server.serve({"search": _found(A, B), str(A): JOB, str(B): JOB})
    linkedin.offers = {A: REFUSED}
    tick(REFUSED)
    last = UTC_NOON + timedelta(minutes=59, seconds=54)
    _seed(engine, 1, last, _an_offer(engine))

    tick(REFUSED)

    assert _reads(engine) == [last + n * TEN for n in range(4)]
    assert [call["tool"] for call in server.calls()] == ["search_jobs", *["get_job_details"] * 2]


def _stop() -> LinkedInStop:
    return LinkedInStop(user_id=1, code="linkedin_auth_required", stopped_at=UTC_NOON)


def test_while_the_account_is_stopped_no_search_runs_and_after_the_resume_it_does(
    data_dir: Path, engine: Engine, server: FictionalServer, client: TestClient, tick: Tick
):
    tick(REFUSED)
    seed_rows(data_dir, _stop())
    tick(REFUSED)

    kept = "linkedin_auth_required"
    refusals = [f"linkedin_search_refused:429:{at}" for at in ("12:00", "13:00")]
    assert (server.starts(), _reads(engine)) == ([], [])
    assert (_row(engine).error, _row(engine).account_error) == (refusals[1], kept)
    assert _errors(engine) == [*refusals, kept]

    assert client.post("/api/linkedin/stops/1/resume").status_code == 204
    assert (_row(engine).account_error, _errors(engine)) == (None, refusals)
    tick(REFUSED)
    assert _searches(server) == 1


@pytest.mark.parametrize("resumed", [False, True])
def test_a_warning_on_a_search_stops_the_account(
    engine: Engine,
    server: FictionalServer,
    client: TestClient,
    tick: Tick,
    monkeypatch: pytest.MonkeyPatch,
    resumed: bool,
):
    server.serve({"search": {"_error_code": "rate_limited"}})
    if resumed:  # before the search's end is written

        def then_resume(*args: Any) -> Any:
            try:
                return account_search(*args)
            finally:
                assert client.post("/api/linkedin/stops/1/resume").status_code == 204

        monkeypatch.setattr(linkedin_search, "account_search", then_resume)

    tick(REFUSED, REFUSED)

    code = None if resumed else "linkedin_rate_limited"
    assert (_row(engine).account_error, _offers(engine)) == (code, {})
    assert ("linkedin_rate_limited" in _errors(engine)) == (not resumed)
    with Session(engine) as session:
        assert [stop.code for stop in session.scalars(select(LinkedInStop))] == [
            "linkedin_rate_limited"
        ]
    tick(REFUSED)
    assert _searches(server) == (2 if resumed else 1)


def test_applai_stopped_before_the_call_makes_none_and_keeps_the_refusal(
    engine: Engine, linkedin: LinkedIn, server: FictionalServer, tick: Tick, cancel: threading.Event
):
    tick(REFUSED)
    cancel.set()
    tick(REFUSED)
    assert (server.starts(), _reads(engine)) == ([], [])
    row = _row(engine)
    assert (row.error, row.account_error) == ("linkedin_search_refused:429:13:00", None)

    cancel.clear()
    tick(REFUSED)
    assert _searches(server) == 1


def test_a_call_applai_was_killed_during_counts_and_the_refusals_are_kept(
    engine: Engine, server: FictionalServer, tick: Tick, monkeypatch: pytest.MonkeyPatch
):
    def killed(*_: Any) -> str:
        raise KeyboardInterrupt

    with monkeypatch.context() as patched, pytest.raises(KeyboardInterrupt):
        patched.setattr(LinkedInServer, "call_tool", killed)
        tick(REFUSED, REFUSED)

    row = _row(engine)
    assert (len(_reads(engine)), row.refusals, row.read_at) == (1, 2, None)
    assert _errors(engine)[-1] == row.error == "linkedin_search_refused:429:13:00"


@pytest.mark.parametrize("before", [0, 48], ids=["all", "two-calls-left"])
def test_a_search_during_a_scans_call_keeps_the_limits_with_it_and_loses_nothing(
    engine: Engine,
    linkedin: LinkedIn,
    server: FictionalServer,
    client: TestClient,
    tick: Tick,
    monkeypatch: pytest.MonkeyPatch,
    before: int,
):
    tick(REFUSED)
    server.serve({"search": _found(A, C), str(A): JOB})  # B is not read: the scan's own error
    known = [_an_offer(engine, f"https://www.linkedin.com/jobs/view/{job}") for job in (A, B)]
    _seed(engine, before, UTC_NOON.replace(hour=0), known[0])
    a_search = threading.Thread(target=tick, args=(REFUSED,))
    calling, at_once, second = threading.Semaphore(1), list[str](), threading.Event()
    call = LinkedInServer.call_tool

    def overlap(self: LinkedInServer, tool: str, arguments: dict[str, Any], *check: Any) -> str:
        if not calling.acquire(blocking=False):
            at_once.append(tool)
            second.set()
        elif a_search.ident is None:
            a_search.start()
            second.wait(1)  # time for the search to reach the server, if it could
        try:
            return call(self, tool, arguments, *check)
        finally:
            calling.release()

    monkeypatch.setattr(LinkedInServer, "call_tool", overlap)
    assert client.post("/api/scan?force=true").status_code == 202
    scanner_of(client).wait(30)
    a_search.join(30)

    reads = _reads(engine)[before:]
    assert (at_once, len(server.calls()), len(reads)) == (
        [],
        min(3, 50 - before),
        len(server.calls()),
    )
    assert all(later - earlier >= TEN for earlier, later in pairwise(reads))
    errors = _errors(engine)
    assert [e for e in errors if e.startswith("linkedin_search_refused")] != []
    tools = [each["tool"] for each in server.calls()]
    if tools.count("get_job_details") == 2:
        assert f"linkedin_offer:{known[1]}:linkedin_not_read" in errors
    if "search_jobs" in tools:
        assert set(_offers(engine)) == {A, B, C}  # the one both have, once
        assert _row(engine).account_error is None
    else:
        assert f"{ACCOUNT}linkedin_limit" in errors
    if not before:
        assert len(tools) == 3
