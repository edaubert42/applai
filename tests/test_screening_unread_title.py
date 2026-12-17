"""An offer whose page is not read yet is screened on everything but its title: its title is its
URL, and a URL's words are not the offer's. Once read, its page's title is screened, before Triage.
Real database, real screening, real scan; the network and the model are fakes."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from itertools import count
from pathlib import Path

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_browser import CARD

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.database import open_database
from applai.models import Offer, OfferOrigin
from applai.offers.screening import screen_offer
from applai.offers.triage import TRIAGE_MODEL
from applai.pipeline.scan import run_scan
from applai.profile import load_profile
from applai.watch.scan import Watch

_urls = count()
STAFF_PATH = "PMO-IA---Chief-of-Staff--H-F-_R0000001-2"


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    write_profile_without_cv_sources(tmp_path)
    engine = open_database(tmp_path)
    yield engine
    engine.dispose()


def _offer(engine: Engine, title: str | None = None, **fields: object) -> int:
    """A new manual offer whose URL holds « Staff », its title that URL unless given."""
    url = f"https://jobs.example.org/exemple-industries/{STAFF_PATH}-{next(_urls)}"
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=url, title=title or url, company="",
                      origin=OfferOrigin.MANUAL, **fields)  # fmt: skip
        session.add(offer)
        session.flush()
        return offer.id


def _scan(engine: Engine, tmp_path: Path, page_title: str) -> tuple[list[str], list[str]]:
    """Scan with a site that answers a page titled page_title; the errors, the pages asked."""
    asked: list[str] = []
    posting = {"@type": "JobPosting", "title": page_title, "description": "Exemple Industries."}
    page = f'<script type="application/ld+json">{json.dumps(posting)}</script>'

    def serve(request: httpx2.Request) -> httpx2.Response:
        asked.append(str(request.url))
        return httpx2.Response(200, text=page, headers={"Content-Type": "text/html"})

    usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
    runner = AgentRunner(FakeBackend([AgentResult(output=CARD, usage=usage)]))
    http = httpx2.Client(transport=httpx2.MockTransport(serve))
    watch = Watch(http=http, runner=runner, ms_client_id=None)
    now = datetime(2026, 11, 20, 11, 0, tzinfo=UTC)
    errors = run_scan(engine, tmp_path, watch, clock=lambda: now).errors
    return [e for e in errors if not e.startswith("Outlook is not set up")], asked


def _read(engine: Engine, offer_id: int) -> Offer:
    with Session(engine) as session:
        return session.get_one(Offer, offer_id)


def test_an_offer_whose_title_is_its_url_is_not_set_aside_by_a_word_of_the_url(
    engine: Engine, tmp_path: Path
):
    offer_id = _offer(engine)

    with Session(engine) as session:
        rule = screen_offer(session, session.get_one(Offer, offer_id), load_profile(tmp_path))

    assert rule is None


def test_an_offer_whose_title_is_its_url_is_still_screened_on_its_other_fields(
    engine: Engine, tmp_path: Path
):
    offer_id = _offer(engine, contract="Stage")

    with Session(engine) as session:
        rule = screen_offer(session, session.get_one(Offer, offer_id), load_profile(tmp_path))

    assert rule == "contract"


def test_a_scan_reads_an_offer_whose_url_holds_a_screened_word_and_triages_it(
    engine: Engine, tmp_path: Path
):
    offer_id = _offer(engine)

    errors, asked = _scan(engine, tmp_path, "Ingénieur IA (H/F)")

    offer = _read(engine, offer_id)
    assert (errors, asked == [offer.url]) == ([], True)
    assert (offer.state, offer.title, offer.screened_rule) == (
        "triaged",
        "Ingénieur IA (H/F)",
        None,
    )


def test_a_scan_sets_an_offer_aside_on_the_title_its_page_gave_before_triage_reads_it(
    engine: Engine, tmp_path: Path
):
    offer_id = _offer(engine)

    errors, _ = _scan(engine, tmp_path, "Staff engineer")

    offer = _read(engine, offer_id)
    assert errors == []
    assert (offer.state, offer.screened_rule) == ("screened_out", "title_word:Staff")
    assert offer.description  # read, so the candidate who rescues it reads it


def test_a_scan_sets_an_offer_with_a_known_title_aside_before_reading_its_page(
    engine: Engine, tmp_path: Path
):
    offer_id = _offer(engine, title="Chief of Staff")

    errors, asked = _scan(engine, tmp_path, "Ingénieur IA (H/F)")

    offer = _read(engine, offer_id)
    assert (errors, asked) == ([], [])
    assert (offer.state, offer.screened_rule) == ("screened_out", "title_word:Staff")
