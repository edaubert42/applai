"""New offers found by searching LinkedIn's public offers page, signed in to nothing: the real app
and the real database; only LinkedIn's answers are fixtures."""

import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest
from fake_microsoft import CLIENT_ID, FakeMicrosoft, alert_mail, signed_in_mailbox
from fastapi import FastAPI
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
    LinkedIn,
)
from linkedin_fakes import card as _card
from linkedin_fakes import results as _page
from linkedin_fakes import write_searches as _write_profile
from scan_setup import NOON, PARIS, Clock, scanner_of, seed_rows
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.control import supervisor
from applai.models import LinkedInRequest, LinkedInSearch, Offer, Scan
from applai.pipeline import linkedin_search
from applai.profile import ProfileError, load_profile
from applai.watch.scan import Watch

FULL = f"linkedin_search_full:{AI_QUERY}"
# The « no-results » block of a page that says it has offers, but whose cards are not read.
NEW_LAYOUT = f'<span class="results-context-header__job-count">1,000+</span>{EMPTY}'
NOT_SET = "linkedin_search_account:linkedin_not_set"  # no test here sets the account's server up
type Tick = Callable[..., None]


@pytest.fixture
def linkedin(clock: Clock) -> LinkedIn:
    return LinkedIn(clock)


@pytest.fixture
def clock() -> Clock:
    return Clock(NOON)


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    _write_profile(tmp_path, AI)
    done = datetime(2026, 11, 20, 9, 31)  # the last slot's, in UTC: none starts with the app
    seed_rows(tmp_path, Scan(user_id=1, by_hand=False, started_at=done, finished_at=done))
    return tmp_path


@pytest.fixture
def client(data_dir: Path, linkedin: LinkedIn, clock: Clock) -> Iterator[TestClient]:
    with TestClient(_app(data_dir, linkedin, clock), base_url="http://127.0.0.1") as client:
        yield client


def _app(data_dir: Path, linkedin: LinkedIn, clock: Clock, demo: bool = False) -> FastAPI:
    none = data_dir / "none"
    return create_app(data_dir, frontend_dir=none, watch=linkedin.watch, clock=clock, demo=demo)


@pytest.fixture
def tick(engine: Engine, data_dir: Path, linkedin: LinkedIn, clock: Clock) -> Tick:
    """What applAI's schedule runs, minutes later; it keeps nothing in memory, as if restarted."""

    def run(minutes: float = 0) -> None:
        clock.now += timedelta(minutes=minutes)
        linkedin_search.tick(engine, data_dir, linkedin.watch, clock, threading.Event())

    return run


def _offers(engine: Engine) -> list[tuple[str, str, str, str]]:
    with Session(engine) as session:
        offers = session.scalars(select(Offer).order_by(Offer.id))
        return [(o.url, o.title, o.company, o.state) for o in offers if o.source is not None]


def _row_errors(engine: Engine) -> dict[str, str | None]:
    with Session(engine) as session:
        return {row.query: row.error for row in session.scalars(select(LinkedInSearch))}


def _scan_errors(client: TestClient) -> list[str]:
    return client.get("/api/scan").json()["last_scan"]["errors"]


def _read_before(data_dir: Path, hours: float = 1) -> None:
    """The search was last read that many hours before NOON."""
    at = NOON.astimezone(UTC).replace(tzinfo=None) - timedelta(hours=hours)
    seed_rows(data_dir, LinkedInSearch(user_id=1, query=AI_QUERY, asked_at=at, read_at=at))


def _full_page(data_dir: Path) -> httpx2.Response:
    """60 cards, of which the profile's words keep one: the others need no read."""
    _write_profile(data_dir, AI, words=["AI"])
    return _page(_card(4100000000), *[_card(4100000000 + n, "Florist") for n in range(1, 60)])


def _view(job: int) -> str:
    return f"https://www.linkedin.com/jobs/view/{job}"


def test_the_searches_are_no_part_of_what_an_agent_receives(data_dir: Path):
    _write_profile(data_dir, AI, DATA, words=["AI"])
    profile = load_profile(data_dir)

    assert profile.targets.linkedin_searches == (tuple(AI), tuple(DATA))
    assert not [key for key in profile.targets.model_dump() if "linkedin" in key]
    assert "linkedin_title_words" not in profile.triage.model_dump()


@pytest.mark.parametrize("search", [[], [" "], ['"']])
def test_a_search_with_no_words_is_refused_as_it_would_find_every_offer(
    data_dir: Path, search: list[str]
):
    _write_profile(data_dir, search)
    with pytest.raises(ProfileError, match=r"targets\.linkedin_searches"):
        load_profile(data_dir)


@pytest.mark.parametrize(("searches", "place"), [([], "Paris"), ([AI], None), ([AI], " ")])
def test_without_searches_or_a_place_nothing_is_requested(
    data_dir: Path, linkedin: LinkedIn, tick: Tick, searches: list[list[str]], place: str | None
):
    _write_profile(data_dir, *searches, place=place)
    tick()
    assert linkedin.requests == []


def test_a_page_adds_each_unknown_offer_whose_title_holds_a_word_and_screens_it(
    data_dir: Path, engine: Engine, linkedin: LinkedIn, tick: Tick
):
    _write_profile(data_dir, AI, words=["AI", "machine learning"])
    excluded = load_profile(data_dir).triage.exclude_title_words[0]
    page = _page(
        _card(4100000001, "Applied AI Engineer &amp; Builder", "Givre Énergie"),
        _card(4100000002, "Maintenance engineer"),  # « ai » inside a word is not the word
        _card(4100000003, f"AI {excluded}"),
        _card(4100000004, "Ingénieur Machine-Learning (H/F)"),
        _card(4100000005, ""),
    )
    linkedin.answers = [page]

    tick()
    tick(60)

    first, second = linkedin.requests
    assert str(first.url.copy_with(query=None)) == "https://www.linkedin.com/jobs/search"
    around = {"location": "Paris", "distance": "25"}
    assert dict(first.url.params) == {"keywords": AI_QUERY, "f_TPR": "r86400", **around}
    assert first.headers["User-Agent"] == "applAI/test"
    assert "Cookie" not in second.headers  # LinkedIn's own, which the client keeps
    found = _offers(engine)
    assert [url for url, *_ in found] == [_view(4100000000 + n) for n in (1, 3, 4)]
    assert [state for *_, state in found] == ["triaged", "screened_out", "triaged"]
    assert found[0][1:3] == ("Applied AI Engineer & Builder", "Givre Énergie")
    with Session(engine) as session:
        offer = session.scalars(select(Offer)).first()
        assert offer and (offer.source, offer.location) == ("search_linkedin", "Paris")


def test_a_title_word_after_a_curly_apostrophe_keeps_the_offer(
    data_dir: Path, engine: Engine, linkedin: LinkedIn, tick: Tick
):
    _write_profile(data_dir, AI, words=["IA"])
    title = "Automatisation des processus par l\N{RIGHT SINGLE QUOTATION MARK}IA"
    linkedin.answers = [_page(_card(4100000001, title))]

    tick()

    assert [(found, state) for _, found, _, state in _offers(engine)] == [(title, "triaged")]


def test_without_words_every_title_is_kept_but_no_offer_already_known(
    data_dir: Path, engine: Engine, linkedin: LinkedIn, tick: Tick
):
    known = [
        ("https://www.linkedin.com/comm/jobs/view/4100000001/", "Read", ""),
        ("https://fr.linkedin.com/jobs/view/ai-engineer-at-x-4100000002?trk=y", "Read", ""),
        ("https://jobs.example.org/3", "AI Engineer (H/F)", "GIVRE Énergie"),
    ]
    seed_rows(data_dir, *(Offer(user_id=1, url=u, title=t, company=c) for u, t, c in known))
    page = _page(
        _card(4100000001, company="A"),
        _card(4100000002, company="B"),
        _card(4100000003, company="Givre Énergie"),  # published again under another id
        *[_card(4100000004, "Florist")] * 2,
    )
    linkedin.answers = [page]

    tick()

    assert [url for url, *_ in _offers(engine)] == [_view(4100000004)]


@pytest.mark.parametrize("day", [20, 21, 22], ids=["friday", "saturday", "sunday"])
def test_one_request_in_20_minutes_and_the_same_search_once_an_hour(
    data_dir: Path, linkedin: LinkedIn, clock: Clock, tick: Tick, day: int
):
    clock.now = NOON.replace(day=day)
    _write_profile(data_dir, AI, DATA, AI)
    for minutes in (0, 19, 1, 20, 19, 1, 20):  # at 0, 19, 20, 40, 59, 60 and 80
        tick(minutes)

    asked = [query for query, _ in linkedin.asked()]
    assert asked == [AI_QUERY, DATA_QUERY, AI_QUERY, DATA_QUERY]  # none at 40: both within the hour


@pytest.mark.parametrize("day", [21, 22], ids=["saturday", "sunday"])
def test_on_a_weekend_no_search_is_asked_for_an_hour_after_a_refusal(
    data_dir: Path, linkedin: LinkedIn, clock: Clock, tick: Tick, day: int
):
    _write_profile(data_dir, AI, DATA)
    linkedin.answers = [httpx2.Response(429)]
    clock.now = NOON.replace(day=day)
    tick()
    tick(20)
    tick(39)
    assert len(linkedin.requests) == 1
    tick(1)
    assert len(linkedin.requests) == 2


@pytest.mark.parametrize("day", [20, 21, 22], ids=["friday", "saturday", "sunday"])
@pytest.mark.parametrize(
    ("at", "requests"), [((7, 59), 0), ((8, 0), 1), ((19, 59), 1), ((20, 0), 0)]
)
def test_it_searches_from_8_to_20_every_day(
    linkedin: LinkedIn, clock: Clock, tick: Tick, day: int, at: tuple[int, int], requests: int
):
    clock.now = datetime(2026, 11, day, *at, tzinfo=PARIS)
    tick()
    assert len(linkedin.requests) == requests


def test_a_search_read_on_sunday_evening_asks_on_monday_for_the_time_since(
    linkedin: LinkedIn, clock: Clock, tick: Tick
):
    clock.now = datetime(2026, 11, 22, 19, 55, tzinfo=PARIS)
    tick()
    clock.now = datetime(2026, 11, 23, 8, 0, tzinfo=PARIS)
    tick()
    assert linkedin.asked()[1:] == [(AI_QUERY, "r43500")]  # 12 hours and 5 minutes


def test_two_ticks_at_once_make_one_request(linkedin: LinkedIn, tick: Tick):
    start = threading.Barrier(2)
    ticks = [threading.Thread(target=lambda: (start.wait(5), tick())) for _ in range(2)]
    for thread in ticks:
        thread.start()
    for thread in ticks:
        thread.join(30)
    assert len(linkedin.requests) == 1


def test_the_period_covers_the_time_since_the_search_was_last_read(
    linkedin: LinkedIn, clock: Clock, tick: Tick
):
    empty = httpx2.Response(200, text=EMPTY)
    linkedin.answers = [empty, _page(_card(1)), _page(_card(1)), httpx2.Response(429)]
    tick()  # Friday, 12:00: never read
    tick(60)
    tick(180)
    tick(60)  # refused: not read
    tick(120)
    clock.now = datetime(2026, 11, 23, 8, 0, tzinfo=PARIS)
    tick()  # Monday

    hours = [int(period.removeprefix("r")) / 3600 for _, period in linkedin.asked()]
    assert hours == [24, 2, 3, 2, 3, 24]


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (httpx2.Response(429), "linkedin_search_refused:429:12:00"),
        (httpx2.Response(999), "linkedin_search_refused:999:12:00"),
        (httpx2.ReadTimeout("slow"), "linkedin_search_not_loaded:12:00"),
        (httpx2.ConnectError("offline"), "linkedin_search_not_loaded:12:00"),
        (AUTHWALL, "linkedin_search_no_list:12:00"),
        (httpx2.Response(200, text=SIGN_IN), "linkedin_search_no_list:12:00"),
        (httpx2.Response(200, text=NEW_LAYOUT), "linkedin_search_no_list:12:00"),
        (_page(_card(4100000001, title="")), "linkedin_search_no_list:12:00"),
    ],
    ids=["429", "999", "timeout", "offline", "authwall", "sign-in", "new-layout", "no-title"],
)
def test_a_failed_search_is_told_waits_an_hour_and_is_read_again(
    data_dir: Path,
    engine: Engine,
    linkedin: LinkedIn,
    client: TestClient,
    tick: Tick,
    answer: Answer,
    code: str,
):
    _write_profile(data_dir, AI, DATA)
    linkedin.answers = [answer]

    tick()
    assert _row_errors(engine) == {AI_QUERY: code}
    refused = not code.startswith("linkedin_search_not_loaded")
    assert _scan_errors(client) == [code, *[NOT_SET] * refused]
    assert _offers(engine) == []

    tick(20)
    tick(39)
    assert len(linkedin.requests) == 1  # the other search waits too

    linkedin.answers = [_page(_card(4100000001)), _page(_card(4100000002, company="Cèdre"))]
    tick(1)
    tick(20)
    assert linkedin.asked() == [(AI_QUERY, "r86400"), (DATA_QUERY, "r86400"), (AI_QUERY, "r86400")]
    assert _row_errors(engine) == {AI_QUERY: None, DATA_QUERY: None}
    assert [url for url, *_ in _offers(engine)] == [_view(4100000001), _view(4100000002)]


def test_a_full_page_adds_its_offers_and_says_to_split_the_search_until_a_page_is_not_full(
    data_dir: Path, engine: Engine, linkedin: LinkedIn, client: TestClient, tick: Tick
):
    cards = [_card(4100000000 + n, company=f"Maison {n}") for n in range(60)]
    linkedin.answers = [
        _page(*cards),
        httpx2.Response(429),
        _page(*cards),
        _page(*cards[:59]),
    ]
    _read_before(data_dir)

    tick()
    assert len(_offers(engine)) == 60
    assert (_row_errors(engine), _scan_errors(client)) == ({AI_QUERY: FULL}, [FULL])

    tick(60)  # a refusal says nothing of the page's size
    refused = "linkedin_search_refused:429:13:09"  # reading the 60 offers took 9 minutes
    told = [FULL, refused, NOT_SET]
    assert (_row_errors(engine), _scan_errors(client)) == ({AI_QUERY: refused}, told)
    tick(60)
    assert (_row_errors(engine), _scan_errors(client)) == ({AI_QUERY: FULL}, [FULL, refused])

    tick(60)
    assert (_row_errors(engine), _scan_errors(client)) == ({AI_QUERY: None}, [refused])
    assert len(_offers(engine)) == 60


@pytest.mark.parametrize(
    ("hours", "told"), [(None, False), (15, False), (4.1, False), (4, True), (2.5, True)]
)
def test_a_page_full_of_a_long_pause_adds_its_offers_without_saying_to_split_the_search(
    data_dir: Path,
    engine: Engine,
    linkedin: LinkedIn,
    client: TestClient,
    tick: Tick,
    hours: float | None,
    told: bool,
):
    """The first read, or the first of the morning: a narrower search would fill its page too."""
    linkedin.answers = [_full_page(data_dir), _full_page(data_dir)]
    if hours is not None:
        _read_before(data_dir, hours)

    tick()
    assert len(_offers(engine)) == 1
    assert _scan_errors(client) == ([FULL] if told else [])
    assert _row_errors(engine) == {AI_QUERY: FULL if told else None}

    tick(60)  # full again, of the last hours only: now it is the search that is too wide
    assert (_row_errors(engine), _scan_errors(client)) == ({AI_QUERY: FULL}, [FULL])


@pytest.mark.parametrize("new_scan", [False, True])
def test_a_page_full_of_a_long_pause_neither_clears_nor_repeats_the_advice_already_given(
    data_dir: Path, linkedin: LinkedIn, client: TestClient, tick: Tick, new_scan: bool
):
    full = [_full_page(data_dir) for _ in range(3)]
    linkedin.answers = [full[0], httpx2.Response(429), *full[1:]]
    _read_before(data_dir)
    tick()
    tick(60)
    told = _scan_errors(client)
    assert told == [FULL, "linkedin_search_refused:429:13:00", NOT_SET]
    if new_scan:
        at = datetime(2026, 11, 20, 14, 0)
        seed_rows(data_dir, Scan(user_id=1, by_hand=True, started_at=at, finished_at=at, errors=[]))
        told = []

    tick(5 * 60)  # says nothing of a short period
    assert linkedin.asked()[-1][1] > "r14400"
    assert _scan_errors(client) == [error for error in told if error != NOT_SET]

    tick(60)
    assert FULL in _scan_errors(client)


@pytest.mark.parametrize("at", [NOON, NOON.replace(hour=21)])
def test_splitting_a_full_search_clears_its_message_before_any_new_search(
    data_dir: Path,
    linkedin: LinkedIn,
    client: TestClient,
    clock: Clock,
    tick: Tick,
    at: datetime,
):
    cards = [_card(4100000000 + n, company=f"Maison {n}") for n in range(60)]
    linkedin.answers = [_page(*cards)]
    _read_before(data_dir)
    tick()
    tick(1)
    assert _scan_errors(client) == [FULL]  # the search is still the profile's

    _write_profile(data_dir, AI[:1], AI[1:])
    clock.now = at + timedelta(minutes=2)  # too soon to ask again, or at night
    tick()

    assert len(linkedin.requests) == 1
    assert _scan_errors(client) == []


@pytest.mark.parametrize(
    "html", [EMPTY, '<span class="results-context-header__job-count"> 0 </span>']
)
def test_a_search_with_no_result_is_read_without_error(
    engine: Engine, linkedin: LinkedIn, client: TestClient, tick: Tick, html: str
):
    linkedin.answers = [httpx2.Response(200, text=html)]
    tick()
    assert (_row_errors(engine), _scan_errors(client)) == ({AI_QUERY: None}, [])


class HeldMailbox(FakeMicrosoft):
    """A mailbox whose first logo runs meanwhile, once its alert is read, before it is stored."""

    def __init__(self, meanwhile: Callable[[], object]) -> None:
        self.meanwhile = meanwhile
        super().__init__()

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "media.licdn.com" and not self.logo_requests:
            self.meanwhile()
        return super()._handle(request)


def test_a_search_during_a_scan_adds_their_common_offer_once_and_no_error_is_lost(
    data_dir: Path, engine: Engine, linkedin: LinkedIn, clock: Clock, tick: Tick
):
    linkedin.answers = [
        _page(_card("0000977062", "IA Engineer", "Vistelle"), _card(4100000009, company="Cèdre")),
        httpx2.Response(429),
    ]
    mailbox = HeldMailbox(lambda: [tick(), tick(60)])
    mailbox.mails.append(alert_mail("linkedin"))  # six offers, IA Engineer among them
    signed_in_mailbox(data_dir, mailbox)
    runner = AgentRunner(FakeBackend([]))
    watch = Watch(http=mailbox.client, runner=runner, ms_client_id=CLIENT_ID)

    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=clock)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/api/scan?force=true").status_code == 202
        scanner_of(client).wait()
        errors = _scan_errors(client)

    assert len(linkedin.requests) == 2
    jobs = [url.rstrip("/").rsplit("/", 1)[-1] for url, *_ in _offers(engine)]
    assert len(jobs) == len(set(jobs)) == 7
    assert {"0000977062", "4100000009"} <= set(jobs)
    assert "linkedin_search_refused:429:13:00" in errors
    assert "linkedin_not_set" in errors  # the scan's own
    assert not [error for error in errors if error.startswith("Outlook")]
    with Session(engine) as session:
        asked = select(LinkedInRequest.status).where(LinkedInRequest.offer_id.is_(None))
        assert session.scalars(asked).all() == [200, 429]  # each request, kept during the scan


@pytest.mark.parametrize("demo", [False, True])
def test_the_app_searches_on_its_own_schedule_but_never_in_the_demo(
    data_dir: Path, linkedin: LinkedIn, clock: Clock, monkeypatch: pytest.MonkeyPatch, demo: bool
):
    monkeypatch.setattr(supervisor, "EVERY_S", 0.02)
    with TestClient(_app(data_dir, linkedin, clock, demo), base_url="http://127.0.0.1"):
        deadline = time.monotonic() + (0.5 if demo else 10)
        while not linkedin.requests and time.monotonic() < deadline:
            time.sleep(0.02)
    assert len(linkedin.requests) == (0 if demo else 1)
