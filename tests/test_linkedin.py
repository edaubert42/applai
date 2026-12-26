import os
import signal
import threading
import time
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from linkedin_fakes import FictionalServer
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.models import LinkedInRead, Offer, OfferState, StateChange
from applai.orchestrator import Actor, move
from applai.watch.linkedin import (
    COMMAND_VARIABLE,
    FAILURES_IN_A_ROW,
    MAX_READS_PER_DAY,
    TOOL,
    LinkedInServer,
    ToolRefused,
    call_tool,
    describe_linkedin_offers,
    read_linkedin_offer,
)

NOON = datetime(2026, 11, 20, 12, 0)
POSTING = "Pivoine Analytics recrute un data engineer.\nPython, SQL."


def _job(text: str, error: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "url": "https://www.linkedin.com/jobs/view/4000000001/",
        "sections": {"job_posting": text},
        "references": {
            "job_posting": [
                {"kind": "company", "url": "/company/pivoine/", "context": "job posting"},
                {"kind": "job", "url": "/jobs/view/4000000009/", "context": "similar job"},
            ]
        },
        "section_errors": {"job_posting": error} if error else {},
    }


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FictionalServer:
    server = FictionalServer(tmp_path)
    monkeypatch.setenv(COMMAND_VARIABLE, server.command)
    return server


def _offer(engine: Engine, job_id: str, **values: Any) -> int:
    with Session(engine) as session:
        url = f"https://www.linkedin.com/comm/jobs/view/{job_id}/?trackingId=x"
        offer = Offer(user_id=1, url=url, title="Data engineer", company="Pivoine Analytics",
                      **values)  # fmt: skip
        session.add(offer)
        session.commit()
        return offer.id


class Clock:
    """A UTC time without a time zone, moved by sleep instead of waiting."""

    def __init__(self, now: datetime = NOON) -> None:
        self.now = now
        self.slept: list[float] = []
        self.on_sleep: Callable[[], None] = lambda: None

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.on_sleep()
        self.slept.append(seconds)
        self.now += timedelta(seconds=seconds)


def _run(engine: Engine, clock: Clock | None = None) -> list[str]:
    clock = clock or Clock()
    with Session(engine) as session:
        return describe_linkedin_offers(session, clock, clock.sleep).errors


def _read_times(engine: Engine) -> list[datetime]:
    with Session(engine) as session:
        return list(session.scalars(select(LinkedInRead.read_at).order_by(LinkedInRead.id)))


def _get(engine: Engine, offer_id: int) -> Offer:
    with Session(engine) as session:
        return session.get_one(Offer, offer_id)


def _changes(engine: Engine) -> list[tuple[str | None, str, str]]:
    with Session(engine) as session:
        changes = session.scalars(select(StateChange)).all()
        return [(change.from_state, change.to_state, change.actor) for change in changes]


def test_the_server_gives_the_offer_its_description(engine: Engine, server: FictionalServer):
    server.serve({"4000000001": _job(POSTING)})
    offer_id = _offer(engine, "4000000001")

    assert _run(engine) == []

    offer = _get(engine, offer_id)
    assert (offer.state, offer.description, offer.detail_error) == ("described", POSTING, None)
    assert _changes(engine) == [("new", "described", "watch")]
    assert server.calls() == [{"tool": "get_job_details", "arguments": {"job_id": "4000000001"}}]


def test_an_old_workflow_offer_is_read_when_its_notion_status_is_a_to_do_one(
    engine: Engine, server: FictionalServer
):
    server.serve({"4000000001": _job(POSTING), "4000000002": _job(POSTING)})
    todo = _offer(engine, "4000000001", origin="old_workflow", notion_status="A postuler ASAP")
    sent = _offer(engine, "4000000002", origin="old_workflow", notion_status="Candidature envoyée")
    clock = Clock()

    with Session(engine) as session:
        errors = describe_linkedin_offers(
            session, clock, clock.sleep, applied_statuses=("Candidature envoyée", "Refus")
        ).errors

    assert errors == []
    assert (_get(engine, todo).state, _get(engine, todo).description) == ("described", POSTING)
    assert (_get(engine, sent).state, _get(engine, sent).description) == ("new", None)
    assert [call["arguments"]["job_id"] for call in server.calls()] == ["4000000001"]


@pytest.mark.parametrize(
    ("job", "error"),
    [
        (_job("  "), "linkedin_no_text"),
        (
            _job("", {"error_type": "description_missing", "error_message": "Pas de texte"}),
            "linkedin_no_text:description_missing",
        ),
        (None, "linkedin_not_read"),
    ],
)
def test_empty_text_or_a_failed_call_records_an_error_and_leaves_the_offer_new(
    engine: Engine, server: FictionalServer, job: dict[str, Any] | None, error: str
):
    server.serve({"4000000001": job} if job else {})
    offer_id = _offer(engine, "4000000001")

    assert _run(engine) == [f"linkedin_offer:{offer_id}:{error}"]

    offer = _get(engine, offer_id)
    assert (offer.state, offer.description, offer.detail_error) == ("new", None, error)
    assert _changes(engine) == []


def test_a_server_that_cannot_start_records_an_error(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv(COMMAND_VARIABLE, str(tmp_path / "absent-server"))
    offer_id = _offer(engine, "4000000001")

    assert _run(engine) == [f"linkedin_offer:{offer_id}:linkedin_not_started"]
    assert _get(engine, offer_id).state == "new"


def test_text_with_a_section_error_is_kept(engine: Engine, server: FictionalServer):
    error = {"error_type": "description_missing", "error_message": "Texte tronqué"}
    server.serve({"4000000001": _job(POSTING, error)})
    offer_id = _offer(engine, "4000000001")

    assert _run(engine) == []

    assert (_get(engine, offer_id).state, _get(engine, offer_id).description) == (
        "described",
        POSTING,
    )


def test_reads_stop_at_the_daily_limit_and_the_next_day_goes_on(
    engine: Engine, server: FictionalServer
):
    server.serve({"4000000001": _job(POSTING), "4000000002": _job(POSTING)})
    first, second = _offer(engine, "4000000001"), _offer(engine, "4000000002")
    with Session(engine) as session:
        session.add_all(
            LinkedInRead(user_id=1, offer_id=first, read_at=NOON - timedelta(minutes=3 * i))
            for i in range(1, MAX_READS_PER_DAY)
        )  # one read left today
        session.commit()

    assert _run(engine) == []
    assert (_get(engine, first).state, _get(engine, second).state) == ("described", "new")
    assert _get(engine, second).detail_error is None

    assert _run(engine, Clock(datetime(2026, 11, 21, 0, 0))) == []
    assert _get(engine, second).state == "described"
    assert len(server.calls()) == 2


def test_a_run_waits_out_the_interval_since_the_last_read_then_reads_each_offer_10_s_apart(
    engine: Engine, server: FictionalServer
):
    server.serve({"4000000001": _job(POSTING), "4000000002": _job(POSTING)})
    first, second = _offer(engine, "4000000001"), _offer(engine, "4000000002")
    with Session(engine) as session:  # a read 4 seconds ago, by an earlier run
        session.add(LinkedInRead(user_id=1, offer_id=first, read_at=NOON - timedelta(seconds=4)))
        session.commit()
    clock = Clock()

    assert _run(engine, clock) == []

    assert clock.slept == [6.0, 10.0]
    assert _read_times(engine)[1:] == [NOON + timedelta(seconds=6), NOON + timedelta(seconds=16)]
    assert (_get(engine, first).state, _get(engine, second).state) == ("described", "described")


def test_an_offer_that_left_new_while_the_run_waited_is_not_read(
    engine: Engine, server: FictionalServer
):
    server.serve({"4000000001": _job(POSTING), "4000000002": _job(POSTING)})
    first, second = _offer(engine, "4000000001"), _offer(engine, "4000000002")
    clock = Clock()

    def screen_out_second() -> None:  # the rest of applAI writes while the run waits
        with Session(engine) as session:
            move(session, session.get_one(Offer, second), OfferState.SCREENED_OUT, Actor.WATCH)
            session.commit()

    clock.on_sleep = screen_out_second

    assert _run(engine, clock) == []

    assert (_get(engine, first).state, _get(engine, second).state) == ("described", "screened_out")
    assert len(server.calls()) == 1


def test_an_offer_moved_during_its_own_call_keeps_its_state_and_the_run_goes_on(
    engine: Engine, server: FictionalServer, monkeypatch: pytest.MonkeyPatch
):
    server.serve({"4000000001": _job(POSTING), "4000000002": _job(POSTING)})
    first, second = _offer(engine, "4000000001"), _offer(engine, "4000000002")

    call = LinkedInServer.call_tool

    def call_while_screened_out(
        self: LinkedInServer, tool: str, arguments: dict[str, Any], *check: Any
    ) -> str:
        if arguments["job_id"] == "4000000001":  # the rest of applAI writes during the call
            with Session(engine) as session:
                move(session, session.get_one(Offer, first), OfferState.SCREENED_OUT, Actor.WATCH)
                session.commit()
        return call(self, tool, arguments, *check)

    monkeypatch.setattr(LinkedInServer, "call_tool", call_while_screened_out)

    assert _run(engine) == []

    assert (_get(engine, first).state, _get(engine, second).state) == ("screened_out", "described")
    assert _get(engine, first).description is None
    assert len(server.calls()) == 2


def test_only_failed_calls_in_a_row_stop_the_reads(engine: Engine, server: FictionalServer):
    server.serve({"4000000003": _job(POSTING)})  # the others fail
    for job_id in ("4000000001", "4000000002"):
        _offer(engine, job_id)
    with Session(engine) as session:  # a URL without a job id: no call, so no failed call
        session.add(Offer(user_id=1, url="https://www.linkedin.com/jobs/", title="Data engineer",
                          company="Pivoine Analytics"))  # fmt: skip
        session.commit()
    for job_id in ("4000000003", "4000000004", "4000000005"):
        _offer(engine, job_id)

    errors = _run(engine)

    assert len(server.calls()) == 5  # fail, fail, (no call), read, fail, fail: never 3 in a row
    assert len(errors) == 5


@pytest.mark.parametrize("tool", ["connect_with_person", "send_message", "easy_apply", "search"])
def test_the_client_refuses_any_tool_but_the_two_that_read_offers(
    server: FictionalServer, tool: str
):
    with pytest.raises(ToolRefused, match=tool):
        call_tool(server.command, tool, {"profile_url": "/in/someone/"})

    assert (server.calls(), server.starts()) == ([], [])


def test_extra_text_block_alongside_job_json_is_ignored(engine: Engine, server: FictionalServer):
    job = _job(POSTING) | {"_extra_blocks": ["Update available: 4.31.0 is out."]}
    server.serve({"4000000001": job})
    offer_id = _offer(engine, "4000000001")

    assert _run(engine) == []

    offer = _get(engine, offer_id)
    assert (offer.state, offer.description, offer.detail_error) == ("described", POSTING, None)


def test_non_json_answer_records_an_error(engine: Engine, server: FictionalServer):
    server.serve({"4000000001": "Update available: 4.31.0 is out."})
    offer_id = _offer(engine, "4000000001")

    assert _run(engine) == [f"linkedin_offer:{offer_id}:linkedin_not_json"]

    offer = _get(engine, offer_id)
    assert (offer.state, offer.description) == ("new", None)


def test_without_the_variable_linkedin_offers_stay_new_with_an_error_naming_it(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv(COMMAND_VARIABLE, raising=False)
    first, second = _offer(engine, "4000000001"), _offer(engine, "4000000002")

    errors = _run(engine)

    assert len(errors) == 1  # the variable is missing once, whatever the offers
    assert errors == ["linkedin_not_set"]
    for offer_id in (first, second):
        offer = _get(engine, offer_id)
        assert offer.state == "new"
        assert offer.detail_error == "linkedin_not_set"
    with Session(engine) as session:
        assert session.scalars(select(LinkedInRead)).all() == []


JOBS = ("4000000001", "4000000002", "4000000003")


def test_a_run_reads_every_offer_through_one_server_started_once(
    engine: Engine, server: FictionalServer
):
    server.serve({job_id: _job(POSTING) for job_id in JOBS})
    offer_ids = [_offer(engine, job_id) for job_id in JOBS]

    assert _run(engine) == []

    assert len(server.starts()) == 1
    assert [_get(engine, offer_id).state for offer_id in offer_ids] == ["described"] * 3


@pytest.mark.parametrize("end", ["daily limit", "stop", "failures in a row"])
def test_no_server_process_is_left_after_the_run_ends(
    engine: Engine, server: FictionalServer, end: str, monkeypatch: pytest.MonkeyPatch
):
    kept: list[LinkedInServer] = []  # the run's server outlives the run: only closing stops it

    start = LinkedInServer.__init__

    def remember(self: LinkedInServer, command: str) -> None:
        start(self, command)
        kept.append(self)

    monkeypatch.setattr(LinkedInServer, "__init__", remember)
    jobs = (*JOBS, "4000000004")
    server.serve({} if end == "failures in a row" else {job_id: _job(POSTING) for job_id in jobs})
    offer_ids = [_offer(engine, job_id) for job_id in jobs]
    if end == "daily limit":
        with Session(engine) as session:
            session.add_all(
                LinkedInRead(user_id=1, offer_id=offer_ids[0], read_at=NOON - timedelta(minutes=i))
                for i in range(1, MAX_READS_PER_DAY - 1)
            )  # two reads left today
            session.commit()
    clock = Clock()
    stop = (lambda: len(server.calls()) == 2) if end == "stop" else None

    with Session(engine) as session:
        describe_linkedin_offers(session, clock, clock.sleep, stop=stop)

    assert len(kept) == 1
    assert len(server.calls()) == (FAILURES_IN_A_ROW if end == "failures in a row" else 2)
    assert len(server.starts()) == 1
    assert [pid for pid in server.starts() if _alive(pid)] == []


def test_a_server_that_exits_after_the_first_read_is_started_again_on_the_third(
    engine: Engine, server: FictionalServer
):
    server.serve({job_id: _job(POSTING) for job_id in JOBS})
    first, second, third = (_offer(engine, job_id) for job_id in JOBS)
    clock = Clock()

    def exit_after_the_first_read() -> None:
        if len(server.calls()) == 1 and len(server.starts()) == 1:
            pid = server.starts()[0]
            if _alive(pid):
                os.kill(pid, signal.SIGKILL)
            deadline = time.monotonic() + 10
            while _alive(pid) and time.monotonic() < deadline:
                time.sleep(0.01)

    clock.on_sleep = exit_after_the_first_read
    error = "linkedin_stopped"

    assert _run(engine, clock) == [f"linkedin_offer:{second}:{error}"]

    states = [_get(engine, offer_id).state for offer_id in (first, second, third)]
    assert states == ["described", "new", "described"]
    assert _get(engine, second).detail_error == error
    assert [call["arguments"]["job_id"] for call in server.calls()] == [JOBS[0], JOBS[2]]
    assert len(server.starts()) == 2
    assert [pid for pid in server.starts() if _alive(pid)] == []


def test_the_open_server_refuses_any_tool_but_the_two_that_read_offers(server: FictionalServer):
    server.serve({"4000000001": _job(POSTING)})

    with closing(LinkedInServer(server.command)) as open_server:
        open_server.call_tool(TOOL, {"job_id": "4000000001"})
        with pytest.raises(ToolRefused, match="connect_with_person"):
            open_server.call_tool("connect_with_person", {"profile_url": "/in/someone/"})

    assert server.calls() == [{"tool": TOOL, "arguments": {"job_id": "4000000001"}}]
    assert len(server.starts()) == 1


def test_a_run_with_no_linkedin_offer_to_read_starts_no_server(
    engine: Engine, server: FictionalServer
):
    with Session(engine) as session:
        for url in ("https://emplois.example.org/offres/42", "https://www.linkedin.com/jobs/"):
            session.add(
                Offer(user_id=1, url=url, title="Data engineer", company="Pivoine Analytics")
            )
        session.commit()

    _run(engine)

    assert server.starts() == []


LINKEDIN_POSTING = (
    "Givre  Énergie\n\n"
    "Ingénieur  IA générative \n\n"
    "Courbevoie, Île-de-France, France · il y a 5 heures · 12 candidats\n\n"
    "Hybride\nTemps plein\nPostuler\nÀ propos de l'offre\nPython et SQL."
)


def test_a_manual_linkedin_offer_gets_title_company_and_location_while_an_alert_keeps_its_own(
    engine: Engine, server: FictionalServer
):
    server.serve({"4000000001": _job(LINKEDIN_POSTING), "4000000002": _job(LINKEDIN_POSTING)})
    manual_url = "https://www.linkedin.com/jobs/view/4000000001/"
    with Session(engine) as session:
        manual = Offer(user_id=1, url=manual_url, title=manual_url, company="")
        alert = Offer(
            user_id=1,
            url="https://www.linkedin.com/comm/jobs/view/4000000002/",
            title="Titre de l'alerte",
            company="Pivoine Analytics",
            location="Paris",
        )
        session.add_all([manual, alert])
        session.commit()
        manual_id, alert_id = manual.id, alert.id

    assert _run(engine) == []

    manual_read = _get(engine, manual_id)
    assert (manual_read.title, manual_read.company, manual_read.location) == (
        "Ingénieur IA générative",
        "Givre Énergie",
        "Courbevoie, Île-de-France, France",
    )
    alert_read = _get(engine, alert_id)
    assert (alert_read.title, alert_read.company, alert_read.location) == (
        "Titre de l'alerte",
        "Pivoine Analytics",
        "Paris",
    )


def test_a_linkedin_text_without_a_header_or_failed_read_leaves_manual_fields_untouched_and_retries(
    engine: Engine, server: FictionalServer
):
    error_page = (
        "Impossible de charger la page\n\n"
        "L'offre d'emploi a été supprimée.\n\n"
        "Accéder aux offres d'emploi"
    )
    server.serve({"4000000001": _job(error_page)})
    first_url = "https://www.linkedin.com/jobs/view/4000000001/"
    second_url = "https://www.linkedin.com/jobs/view/4000000002/"
    with Session(engine) as session:
        first = Offer(user_id=1, url=first_url, title=first_url, company="")
        second = Offer(user_id=1, url=second_url, title=second_url, company="")
        session.add_all([first, second])
        session.commit()
        first_id, second_id = first.id, second.id

    assert _run(engine) == [f"linkedin_offer:{second_id}:linkedin_not_read"]

    first_read = _get(engine, first_id)
    assert (first_read.state, first_read.title, first_read.company, first_read.location) == (
        "described",
        first_url,
        "",
        None,
    )
    second_failed = _get(engine, second_id)
    assert (second_failed.state, second_failed.title, second_failed.company) == (
        "new",
        second_url,
        "",
    )
    assert second_failed.detail_error == "linkedin_not_read"

    server.serve({"4000000002": _job(LINKEDIN_POSTING)})
    assert _run(engine, Clock(NOON + timedelta(seconds=20))) == []

    second_retried = _get(engine, second_id)
    assert (second_retried.state, second_retried.title, second_retried.company) == (
        "described",
        "Ingénieur IA générative",
        "Givre Énergie",
    )


def test_an_offer_read_for_google_during_a_runs_call_waits_for_it(
    engine: Engine, server: FictionalServer, monkeypatch: pytest.MonkeyPatch
):
    server.serve({"4000000001": _job(POSTING), "4000000002": _job("Lue pour Google.")})
    _offer(engine, "4000000001")
    with Session(engine) as session:
        found = Offer(user_id=1, url="https://www.google.com/search?q=x", title="IA", company="X")
        session.add(found)
        session.commit()
        found_id = found.id
    texts: list[str] = []
    calling, at_once = threading.Semaphore(1), threading.Event()

    def read_for_google() -> None:
        with Session(engine) as session:
            url, later = (
                "https://www.linkedin.com/jobs/view/4000000002",
                NOON + timedelta(minutes=1),
            )
            offer = session.get_one(Offer, found_id)
            texts.append(read_linkedin_offer(session, offer, url, later))

    reading = threading.Thread(target=read_for_google)
    call = LinkedInServer.call_tool

    def overlap(self: LinkedInServer, tool: str, arguments: dict[str, Any], *check: Any) -> str:
        if not calling.acquire(blocking=False):
            at_once.set()
        elif reading.ident is None:
            reading.start()
            at_once.wait(0.5)  # time for the other read to reach the server, if it could
        text = call(self, tool, arguments, *check)
        calling.release()
        return text

    monkeypatch.setattr(LinkedInServer, "call_tool", overlap)

    assert _run(engine) == []
    reading.join(30)

    assert (at_once.is_set(), texts) == (False, ["Lue pour Google."])
    assert len(server.calls()) == len(_read_times(engine)) == 2
    # its time is taken after the wait, so the next call's 10 seconds run from its own
    assert max(_read_times(engine)) >= NOON + timedelta(minutes=1, seconds=0.4)
