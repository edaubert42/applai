"""The offers of a LinkedIn search read and triaged at once: the real app, the real database and the
fictional MCP server; only LinkedIn's public pages and Triage's answers are fixtures."""

import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from linkedin_fakes import (
    AI,
    AUTHWALL,
    SIGN_IN,
    TRIAGED,
    Answer,
    FictionalServer,
    LinkedIn,
    card,
    offer_page,
    results,
    write_searches,
)
from scan_setup import NOON, Clock, scanner_of, seed_rows
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentSpec, FailureKind, FakeBackend
from applai.app import create_app
from applai.control import supervisor
from applai.models import LinkedInRead, Offer, Scan
from applai.offers.triage import AGENT as TRIAGE
from applai.pipeline import linkedin_round, linkedin_search
from applai.profile import load_profile
from applai.watch.linkedin import COMMAND_VARIABLE, LinkedInServer
from applai.watch.scan import Watch, read_linkedin

A, B, C, D = 4100000001, 4100000002, 4100000003, 4100000004
TEXT = "Pivoine Analytics\nrecrute.\nPython et SQL.\nRAG"
JOB = {"sections": {"job_posting": "Lu avec le compte."}}
WARNED = {"_error_code": "rate_limited"}
TEN = timedelta(seconds=10)
REFUSED = httpx2.Response(429)
REMOVED = "https://www.linkedin.com/jobs/ai-engineer-jobs?trk=expired_jd_redirect"

type Tick = Callable[..., None]


@pytest.fixture
def clock() -> Clock:
    return Clock(NOON)


@pytest.fixture
def triages() -> list[AgentResult | Exception]:
    """What Triage answers, run after run: a test parametrizes it for a failure."""
    return [TRIAGED] * 10


@pytest.fixture
def linkedin(clock: Clock, triages: list[AgentResult | Exception]) -> LinkedIn:
    return LinkedIn(clock, triages)


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_searches(tmp_path, AI)
    done = datetime(2026, 11, 20, 9, 31)  # the last slot's, in UTC: none starts with the app
    seed_rows(tmp_path, Scan(user_id=1, by_hand=False, started_at=done, finished_at=done))
    return tmp_path


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FictionalServer:
    server = FictionalServer(tmp_path)
    server.serve({str(job): JOB for job in (A, B, C, D)})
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
    """What applAI's schedule runs; the search finds these jobs, each of another company."""

    def run(*jobs: int, answer: Answer | None = None) -> None:
        cards = [card(job, company=f"Maison {job}") for job in jobs]
        linkedin.answers = [answer or results(*cards)] if answer or jobs else []  # none found
        linkedin_search.tick(engine, data_dir, linkedin.watch, clock, cancel)

    return run


def _offers(engine: Engine) -> dict[int, Offer]:
    with Session(engine) as session:
        return {int(o.url.rsplit("/", 1)[-1]): o for o in session.scalars(select(Offer))}


def _states(engine: Engine) -> dict[int, str]:
    return {job: offer.state for job, offer in _offers(engine).items()}


def _reads(engine: Engine) -> list[datetime]:
    with Session(engine) as session:
        return list(session.scalars(select(LinkedInRead.read_at).order_by(LinkedInRead.id)))


def _seed_reads(engine: Engine, count: int) -> None:
    """Reads of the account earlier in the day."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url="https://jobs.example.org/0", title="Lue", company="Cèdre")
        offer.state = "declined"
        session.add(offer)
        session.flush()
        morning = datetime(2026, 11, 20, 8, 0)
        session.add_all(
            LinkedInRead(user_id=1, offer_id=offer.id, read_at=morning + n * TEN)
            for n in range(count)
        )


def _called(server: FictionalServer) -> list[int]:
    return [int(call["arguments"]["job_id"]) for call in server.calls()]


def _errors(engine: Engine) -> list[str]:
    with Session(engine) as session:
        scan = session.scalars(select(Scan).order_by(Scan.id.desc())).first()
        assert scan is not None
        return [error for error in scan.errors if not error.startswith("Outlook")]


def _scan(client: TestClient) -> None:
    assert client.post("/api/scan?force=true").status_code == 202
    scanner_of(client).wait(30)


def _by_hand(client: TestClient, job: int) -> None:
    pasted = {"title": "AI Engineer", "company": "Cèdre", "text": "Collé par la candidate."}
    body = {"url": f"https://www.linkedin.com/jobs/view/{job}"} | pasted
    assert client.post("/api/by-hand", json=body).status_code == 201


def _during_calls(monkeypatch: pytest.MonkeyPatch, run: Callable[[int], object]) -> None:
    """Run it during each call to the MCP server, given the call's job."""
    call = LinkedInServer.call_tool

    def held(self: LinkedInServer, tool: str, arguments: dict[str, Any], *check: Any) -> str:
        run(int(arguments["job_id"]))
        return call(self, tool, arguments, *check)

    monkeypatch.setattr(LinkedInServer, "call_tool", held)


def test_each_new_offer_is_read_from_its_public_page_10_seconds_apart_then_triaged_at_once(
    data_dir: Path, engine: Engine, linkedin: LinkedIn, server: FictionalServer, tick: Tick
):
    during: list[dict[int, str]] = []
    linkedin.on_view = lambda job: during.append(_states(engine))
    linkedin.offers[B] = offer_page(text="Du Python.")

    tick(A, B, C)

    assert linkedin.views == [(A, NOON), (B, NOON + TEN), (C, NOON + 2 * TEN)]
    assert during[1] == {A: "triaged", B: "new", C: "new"}
    assert _states(engine) == {A: "triaged", B: "triaged", C: "triaged"}
    offers = _offers(engine)
    assert offers[A].description == TEXT  # neither the banner nor the similar jobs
    assert offers[B].description == TEXT.replace("Python et SQL.", "Du Python.")
    assert offers[A].logo is None  # the page's image is LinkedIn's
    assert [r.headers.get("Cookie") for r in linkedin.others] == [None] * 3
    assert (_reads(engine), server.calls(), _errors(engine)) == ([], [], [])


def test_an_offer_the_screening_sets_aside_is_not_read(
    data_dir: Path, engine: Engine, linkedin: LinkedIn, tick: Tick
):
    excluded = load_profile(data_dir).triage.exclude_title_words[0]
    tick(answer=results(card(A, f"AI {excluded}"), card(B)))
    assert [job for job, _ in linkedin.views] == [B]
    assert _states(engine) == {A: "screened_out", B: "triaged"}


@pytest.mark.parametrize(
    "answer",
    [
        REFUSED,
        httpx2.Response(404),
        httpx2.ReadTimeout("slow"),
        AUTHWALL,
        httpx2.Response(302, headers={"Location": REMOVED}),
        httpx2.Response(200, text=SIGN_IN),
        httpx2.Response(200, text="<main>Une page sans le texte.</main>"),
    ],
    ids=["429", "404", "timeout", "authwall", "other-offers", "sign-in", "no-text"],
)
def test_after_a_refusal_this_offer_and_the_next_ones_go_through_the_account(
    engine: Engine, linkedin: LinkedIn, server: FictionalServer, tick: Tick, answer: Answer
):
    linkedin.offers[B] = answer

    tick(A, B, C, D)

    assert [job for job, _ in linkedin.views] == [A, B]
    assert len(linkedin.others) == 2  # no redirect followed
    assert _called(server) == [B, C, D]
    start = NOON.astimezone(UTC).replace(tzinfo=None) + TEN
    assert _reads(engine) == [start, start + TEN, start + 2 * TEN]
    assert len(server.starts()) == 1
    assert _states(engine) == dict.fromkeys((A, B, C, D), "triaged")
    assert _offers(engine)[B].description == "Lu avec le compte."
    assert _errors(engine) == []


def test_a_redirect_to_the_same_offers_address_is_followed_without_a_cookie(
    engine: Engine, linkedin: LinkedIn, server: FictionalServer, tick: Tick
):
    moved = f"https://fr.linkedin.com/jobs/view/ai-engineer-{A}"
    there = httpx2.Response(302, headers={"Location": moved})
    linkedin.on_view = lambda job: linkedin.offers.update(
        {A: there if len(linkedin.views) == 1 else offer_page()}
    )

    tick(A)

    assert str(linkedin.others[1].url) == moved
    assert "Cookie" not in linkedin.others[1].headers
    assert (_states(engine), server.calls()) == ({A: "triaged"}, [])


def test_at_the_days_limit_the_round_ends_and_the_next_scan_reads_the_offers(
    engine: Engine, linkedin: LinkedIn, server: FictionalServer, tick: Tick, client: TestClient
):
    _seed_reads(engine, 49)
    linkedin.offers[A] = REFUSED

    tick(A, B, C)

    offers = _offers(engine)
    assert _called(server) == [A]
    assert (offers[B].state, offers[B].detail_error) == ("new", "linkedin_limit")
    assert (offers[C].state, offers[C].detail_error) == ("new", None)
    assert _errors(engine) == [f"linkedin_offer:{offers[B].id}:linkedin_limit"]
    sites = {row["id"]: row for row in client.get("/api/services").json()["sites"]}
    search = sites["search_linkedin"]  # the limit is applAI's own: no session to check
    assert (search["state"] != "red", search["hint"] != "check_linkedin") == (True, True)
    assert search["last_error"] is None

    linkedin.clock.now += timedelta(days=1)
    _scan(client)
    assert _called(server) == [A, C, B]
    assert [_states(engine)[job] for job in (A, B, C)] == ["triaged"] * 3


def test_without_the_server_the_round_ends_with_one_error_naming_it(
    engine: Engine, linkedin: LinkedIn, tick: Tick
):
    linkedin.offers[B] = REFUSED
    tick(A, B, C)
    offers = _offers(engine)
    assert [offers[job].state for job in (A, B, C)] == ["triaged", "new", "new"]
    assert offers[B].detail_error == "linkedin_not_set"
    assert (_errors(engine), _reads(engine)) == (["linkedin_not_set"], [])


def test_after_3_failed_calls_in_a_row_the_round_stops_and_the_next_one_leaves_them_to_the_scan(
    engine: Engine, linkedin: LinkedIn, server: FictionalServer, tick: Tick, client: TestClient
):
    server.serve({})  # the server knows no job: each call fails
    linkedin.offers[A] = REFUSED

    tick(A, B, C, D)

    ids = [_offers(engine)[job].id for job in (A, B, C)]
    failed = [f"linkedin_offer:{offer_id}:linkedin_not_read" for offer_id in ids]
    assert _errors(engine) == [*failed, "linkedin_scan_stopped:3"]
    assert _states(engine) == dict.fromkeys((A, B, C, D), "new")

    linkedin.clock.now += timedelta(hours=1)
    tick()  # D was never tried: its public page is
    assert ([job for job, _ in linkedin.views], _called(server)) == ([A, D], [A, B, C])

    server.serve({str(job): JOB for job in (A, B, C)})
    _scan(client)
    assert _states(engine) == dict.fromkeys((A, B, C, D), "triaged")


def test_a_warning_ends_the_round_and_until_the_resume_only_public_pages_are_read(
    engine: Engine, linkedin: LinkedIn, server: FictionalServer, tick: Tick, client: TestClient
):
    server.serve({str(A): WARNED} | {str(job): JOB for job in (B, C)})
    linkedin.offers[A] = REFUSED

    tick(A, B, C)

    kept = "linkedin_rate_limited"
    offers = _offers(engine)
    assert [(offers[job].state, offers[job].detail_error) for job in (A, B, C)] == [
        ("new", kept),
        ("new", None),
        ("new", None),
    ]
    assert (_called(server), _errors(engine)) == ([A], [kept])

    linkedin.clock.now += timedelta(hours=1)
    linkedin.offers[C] = REFUSED
    tick()  # B's public page needs no account, C waits for it
    assert _states(engine) == {A: "new", B: "triaged", C: "new"}
    assert (_offers(engine)[C].detail_error, _called(server), _errors(engine)) == (
        None,
        [A],
        [kept],
    )

    assert client.post("/api/linkedin/stops/1/resume").status_code == 204
    assert _errors(engine) == []
    server.serve({str(job): JOB for job in (A, C)})
    linkedin.clock.now += timedelta(hours=1)
    tick()
    assert _called(server) == [A, A, C]
    assert _states(engine) == dict.fromkeys((A, B, C), "triaged")


def test_a_round_that_waited_for_a_scans_warned_call_calls_nothing(
    engine: Engine,
    linkedin: LinkedIn,
    server: FictionalServer,
    tick: Tick,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    server.serve({str(A): WARNED, str(B): JOB})
    with Session(engine) as session, session.begin():  # a job alert's, which the scan reads
        url = f"https://www.linkedin.com/jobs/view/{A}"
        session.add(Offer(user_id=1, url=url, title="AI Engineer", company="Cèdre"))
    linkedin.offers[B] = REFUSED
    a_round = threading.Thread(target=tick, args=(B,))

    def overlap(_job: int) -> None:
        if a_round.ident is None:
            a_round.start()
            a_round.join(0.5)  # time for its call, if it could make one

    _during_calls(monkeypatch, overlap)
    _scan(client)
    a_round.join(30)

    assert _called(server) == [A]
    assert (_states(engine), _offers(engine)[B].detail_error) == ({A: "new", B: "new"}, None)
    assert _errors(engine) == ["linkedin_rate_limited"]


def test_a_resume_before_the_round_ends_leaves_no_error_that_says_to_resume(
    engine: Engine,
    linkedin: LinkedIn,
    server: FictionalServer,
    tick: Tick,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    server.serve({str(A): WARNED})
    linkedin.offers[A] = REFUSED

    def then_resume(*args: Any) -> None:
        read_linkedin(*args)
        assert client.post("/api/linkedin/stops/1/resume").status_code == 204

    monkeypatch.setattr(linkedin_round, "read_linkedin", then_resume)
    tick(A)

    assert (_called(server), _errors(engine)) == ([A], [])
    assert (_states(engine), _offers(engine)[A].detail_error) == ({A: "new"}, None)


def test_a_warning_on_an_offer_the_candidate_takes_meanwhile_stops_the_account_not_the_offer(
    engine: Engine,
    linkedin: LinkedIn,
    server: FictionalServer,
    tick: Tick,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    server.serve({str(A): WARNED, str(B): JOB})
    linkedin.offers[A] = REFUSED
    _during_calls(monkeypatch, lambda job: _by_hand(client, job))

    tick(A, B)

    assert _states(engine) == {A: "accepted", B: "new"}
    assert _offers(engine)[A].detail_error is None
    assert (_called(server), _errors(engine)) == ([A], ["linkedin_rate_limited"])


def test_one_failed_call_leaves_its_offer_new_and_the_round_goes_on(
    engine: Engine, linkedin: LinkedIn, server: FictionalServer, tick: Tick
):
    server.serve({str(B): JOB})
    linkedin.offers[A] = REFUSED
    tick(A, B)
    offers = _offers(engine)
    assert (offers[A].state, offers[B].state) == ("new", "triaged")
    assert offers[A].detail_error == "linkedin_not_read"
    assert _errors(engine) == [f"linkedin_offer:{offers[A].id}:linkedin_not_read"]


@pytest.mark.parametrize(
    "page",
    [
        offer_page("No longer accepting applications"),
        offer_page("Les candidatures ne sont plus acceptées"),
        httpx2.Response(200, text="<main>N&rsquo;accepte plus de candidatures</main>"),
    ],
    ids=["en", "fr", "no-text"],
)
def test_a_public_page_that_says_the_offer_is_closed_sets_it_aside(
    engine: Engine,
    linkedin: LinkedIn,
    server: FictionalServer,
    tick: Tick,
    page: httpx2.Response,
):
    linkedin.offers[A] = page
    tick(A, B)
    assert _states(engine) == {A: "screened_out", B: "triaged"}
    assert _offers(engine)[A].screened_rule == "closed"
    assert (len(linkedin.backend.specs), server.calls()) == (1, [])


@pytest.mark.parametrize("before", [0, 48], ids=["all", "two-reads-left"])
def test_a_round_during_a_scans_call_waits_for_it_and_keeps_the_limits_with_it(
    engine: Engine,
    linkedin: LinkedIn,
    server: FictionalServer,
    tick: Tick,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    before: int,
):
    _seed_reads(engine, before)
    with Session(engine) as session, session.begin():  # the job alerts', which the scan reads
        for job in (A, B):
            url = f"https://www.linkedin.com/jobs/view/{job}"
            session.add(Offer(user_id=1, url=url, title="AI Engineer", company=f"Maison {job}"))
    linkedin.offers[C] = REFUSED
    a_round = threading.Thread(target=tick, args=(C, D))
    calling, at_once, second = threading.Semaphore(1), list[int](), threading.Event()

    def overlap(job: int) -> None:
        if not calling.acquire(blocking=False):
            at_once.append(job)
            second.set()
            return
        if a_round.ident is None:
            a_round.start()
            second.wait(1)  # time for the round to reach the server, if it could
        calling.release()

    _during_calls(monkeypatch, overlap)
    _scan(client)
    a_round.join(30)

    assert at_once == []
    calls, reads = _called(server), _reads(engine)[before:]
    assert len(calls) == len(set(calls)) == len(reads) == min(4, 50 - before)
    assert all(later - earlier >= TEN for earlier, later in pairwise(reads))
    assert len(server.starts()) == 1  # one browser, shared
    triaged = {job for job, state in _states(engine).items() if state == "triaged"}
    assert triaged == set(calls)
    assert len(linkedin.backend.specs) == len(calls)
    assert not [error for error in _errors(engine) if "triaged" in error]


def test_a_scan_started_while_the_round_reads_an_offer_neither_reads_nor_triages_it_again(
    engine: Engine, linkedin: LinkedIn, server: FictionalServer, tick: Tick, client: TestClient
):
    def scan_meanwhile(_job: int) -> None:
        assert client.post("/api/scan?force=true").status_code == 202
        deadline = time.monotonic() + 10
        while scanner_of(client).status().linkedin_progress is None:  # it has the offer to read
            assert time.monotonic() < deadline
            time.sleep(0.01)
        deadline = time.monotonic() + 1  # time for its call, if it could make one
        while not server.calls() and time.monotonic() < deadline:
            time.sleep(0.01)

    linkedin.on_view = scan_meanwhile
    tick(A)
    scanner_of(client).wait(30)

    assert _states(engine) == {A: "triaged"}
    assert _offers(engine)[A].description == TEXT
    assert (server.calls(), len(linkedin.backend.specs), _errors(engine)) == ([], 1, [])


@pytest.mark.parametrize("reader", ["public", "account", "account-fails", "triage"])
def test_an_offer_the_candidate_takes_by_hand_while_the_round_reads_it_stays_theirs(
    engine: Engine,
    linkedin: LinkedIn,
    server: FictionalServer,
    tick: Tick,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    reader: str,
):
    def take(job: int) -> None:
        if job == A:
            _by_hand(client, A)

    if reader == "public":
        linkedin.on_view = take
    elif reader == "triage":
        run = FakeBackend.run

        def triage(self: FakeBackend, spec: AgentSpec) -> AgentResult:
            if not self.specs:
                take(A)
            return run(self, spec)

        monkeypatch.setattr(FakeBackend, "run", triage)
    else:
        linkedin.offers[A] = REFUSED
        server.serve({str(B): JOB} | ({} if reader == "account-fails" else {str(A): JOB}))
        _during_calls(monkeypatch, take)

    tick(A, B)

    assert _states(engine) == {A: "accepted", B: "triaged"}
    offer = _offers(engine)[A]
    pasted = "Collé par la candidate."
    assert offer.description == (TEXT if reader == "triage" else pasted)
    assert (offer.detail_error, _errors(engine)) == (None, [])


@pytest.mark.parametrize("reader", ["public", "account"])
@pytest.mark.parametrize("then", ["round", "scan"])
def test_a_stop_leaves_the_offers_not_read_new_and_the_next_run_takes_each_once(
    engine: Engine,
    linkedin: LinkedIn,
    server: FictionalServer,
    tick: Tick,
    client: TestClient,
    cancel: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
    reader: str,
    then: str,
):
    if reader == "public":
        linkedin.on_view = lambda job: cancel.set()
    else:
        linkedin.offers[A] = REFUSED
        _during_calls(monkeypatch, lambda job: cancel.set())

    tick(A, B, C)

    assert _states(engine) == {A: "triaged", B: "new", C: "new"}
    offers = _offers(engine)
    assert (offers[B].detail_error, offers[C].detail_error, _errors(engine)) == (None, None, [])

    cancel.clear()
    linkedin.on_view, linkedin.views = lambda job: None, []
    monkeypatch.undo()
    monkeypatch.setenv(COMMAND_VARIABLE, server.command)
    linkedin.clock.now += timedelta(hours=1)
    before = len(server.calls())
    if then == "round":
        tick(B)  # still in the results
        assert [job for job, _ in linkedin.views] == [B, C]
    else:
        _scan(client)
        assert _called(server)[before:] == [B, C]
    assert _states(engine) == dict.fromkeys((A, B, C), "triaged")
    assert len(linkedin.backend.specs) == 3


def test_applai_stops_without_waiting_for_the_rounds_next_page(
    data_dir: Path, engine: Engine, linkedin: LinkedIn, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(supervisor, "EVERY_S", 0.02)
    linkedin.answers = [results(card(A), card(B, company="Cèdre"))]
    watch = Watch(http=linkedin.watch.http, runner=linkedin.watch.runner, ms_client_id=None)
    app = create_app(data_dir, data_dir / "none", watch, linkedin.clock)  # it really sleeps
    with TestClient(app, base_url="http://127.0.0.1"):
        deadline = time.monotonic() + 10
        while _states(engine).get(A) != "triaged" and time.monotonic() < deadline:
            time.sleep(0.02)
        stopped_at = time.monotonic()
    assert time.monotonic() - stopped_at < 5
    assert _states(engine) == {A: "triaged", B: "new"}


LIMITED = AgentError(TRIAGE, FailureKind.RATE_LIMIT, "code 1")


@pytest.mark.parametrize("triages", [[LIMITED, LIMITED, TRIAGED, TRIAGED]])
def test_a_triage_that_fails_leaves_the_offer_described_and_the_next_scan_triages_it(
    engine: Engine, linkedin: LinkedIn, tick: Tick, client: TestClient
):
    tick(A, B)

    assert _states(engine) == {A: "described", B: "described"}
    said = "Tri impossible pour 2 offres : limite d'usage atteinte. Nouvel essai au prochain scan."
    assert _errors(engine) == [said]

    _scan(client)
    assert _states(engine) == {A: "triaged", B: "triaged"}
    assert _errors(engine) == []
    assert len(linkedin.views) == 2


def test_a_refused_search_is_followed_by_no_page(
    engine: Engine, linkedin: LinkedIn, tick: Tick, cancel: threading.Event
):
    linkedin.on_view = lambda job: cancel.set()
    tick(A, B)
    cancel.clear()
    linkedin.clock.now += timedelta(hours=1)
    tick(answer=REFUSED)
    assert [job for job, _ in linkedin.views] == [A]
    assert _states(engine) == {A: "triaged", B: "new"}
