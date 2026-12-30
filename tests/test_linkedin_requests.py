"""Each request to LinkedIn's public pages kept, answered or not (#1534): the real database; only
LinkedIn's answers and Triage's are fixtures."""

import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import httpx2
import pytest
from linkedin_fakes import AUTHWALL, Answer, LinkedIn, card, offer_page, results
from linkedin_fakes import data_dir as data_dir  # fixture
from scan_setup import NOON, Clock
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.models import LinkedInRequest, Offer
from applai.pipeline import linkedin_search

A, B, C = 4100000001, 4100000002, 4100000003
UTC_NOON, TEN = datetime(2026, 11, 20, 11, 0), timedelta(seconds=10)
REFUSED, OFFLINE = httpx2.Response(429), httpx2.ConnectError("offline")

type Tick = Callable[[Answer], None]


@pytest.fixture
def linkedin() -> LinkedIn:
    return LinkedIn(Clock(NOON))


@pytest.fixture
def tick(engine: Engine, data_dir: Path, linkedin: LinkedIn) -> Tick:
    def run(answer: Answer) -> None:
        linkedin.answers = [answer]
        linkedin_search.tick(engine, data_dir, linkedin.watch, linkedin.clock, threading.Event())

    return run


def _kept(engine: Engine) -> list[tuple[datetime, int | None, int | None]]:
    """When each request was made, the LinkedIn id of its offer, none for a search, and its HTTP
    status, none when it did not load."""
    with Session(engine) as session:
        jobs = {o.id: int(o.url.rsplit("/", 1)[-1]) for o in session.scalars(select(Offer))}
        rows = session.scalars(select(LinkedInRequest).order_by(LinkedInRequest.id))
        return [
            (row.asked_at, jobs[row.offer_id] if row.offer_id else None, row.status) for row in rows
        ]


def test_a_search_and_each_offer_page_keep_their_time_and_status(
    engine: Engine, linkedin: LinkedIn, tick: Tick
):
    linkedin.offers[B] = REFUSED
    tick(results(*[card(job, company=f"Maison {job}") for job in (A, B, C)]))
    assert _kept(engine) == [
        (UTC_NOON, None, 200),
        (UTC_NOON, A, 200),
        (UTC_NOON + TEN, B, 429),  # C goes through the account: no public page is asked
    ]


@pytest.mark.parametrize(("answer", "status"), [(REFUSED, 429), (AUTHWALL, 302), (OFFLINE, None)])
def test_a_failed_search_is_kept_with_its_status_or_none_when_it_did_not_load(
    engine: Engine, linkedin: LinkedIn, tick: Tick, answer: Answer, status: int | None
):
    tick(answer)
    linkedin.clock.now += timedelta(minutes=59)
    tick(answer)  # within the hour: nothing is asked, so nothing is kept
    assert _kept(engine) == [(UTC_NOON, None, status)]


def test_an_offer_page_that_does_not_load_is_kept_and_a_redirect_followed_is_two_requests(
    engine: Engine, linkedin: LinkedIn, tick: Tick
):
    moved = {"Location": f"https://fr.linkedin.com/jobs/view/ai-engineer-{A}"}
    there = httpx2.Response(302, headers=moved)
    linkedin.offers[B] = OFFLINE
    linkedin.on_view = lambda job: linkedin.offers.update(
        {A: there if len(linkedin.views) == 1 else offer_page()}
    )
    tick(results(card(A), card(B, company="Cèdre")))
    kept = [(job, status) for _, job, status in _kept(engine)]
    assert kept == [(None, 200), (A, 302), (A, 200), (B, None)]
