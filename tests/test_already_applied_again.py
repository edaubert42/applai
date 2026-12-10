"""already_applied reaches an offer past screening: a waiting offer at the next scan after a
send, a described one after its Triage. Through the real scan, on a real database."""

from datetime import datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from test_scan import SITE, Clock, _scanner, _seed  # pyright: ignore[reportPrivateUsage]
from test_scan import app as app  # pyright: ignore[reportUnusedImport]
from test_scan import backend as backend  # pyright: ignore[reportUnusedImport]
from test_scan import cards as cards  # pyright: ignore[reportUnusedImport]
from test_scan import clock as clock  # pyright: ignore[reportUnusedImport]
from test_scan import data_dir as data_dir  # pyright: ignore[reportUnusedImport]
from test_scan import network as network  # pyright: ignore[reportUnusedImport]

from applai.agents import FakeBackend
from applai.database import open_database
from applai.models import Application, Offer
from applai.watch.notion import SENT_STATUS

BRIGHTLAKE = "Brightlake"


def _twin_of(data_dir: Path, title: str, company: str = BRIGHTLAKE, **fields: object) -> int:
    """A fictional offer of another URL, with an application in the given state if one is given."""
    application = cast(str | None, fields.pop("application", None))
    [offer_id] = _seed(
        data_dir,
        Offer(
            user_id=1, url=f"{SITE}/twin", title=title, company=company, state="accepted", **fields
        ),
    )
    if application:
        _seed(data_dir, Application(user_id=1, offer_id=offer_id, state=application))
    return offer_id


def _read(data_dir: Path, offer_id: int) -> Offer:
    engine = open_database(data_dir)
    with Session(engine) as session:
        offer = session.get_one(Offer, offer_id)
    engine.dispose()
    return offer


def _scanned(data_dir: Path, app: FastAPI, **fields: object) -> Offer:
    """Seed a new offer « AI Engineer » at Brightlake, run the startup scan, read the offer."""
    values: dict[str, object] = {"title": "AI Engineer", "company": BRIGHTLAKE} | fields
    [offer_id] = _seed(data_dir, Offer(user_id=1, url=f"{SITE}/again", **values))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()
    return _read(data_dir, offer_id)


@pytest.mark.parametrize(
    "twin",
    [{"application": "sent"}, {"origin": "old_workflow", "notion_status": SENT_STATUS}],
    ids=["sent-by-applai", "sent-in-notion"],
)
def test_a_triaged_twin_is_set_aside_at_the_next_scan_after_the_send(
    data_dir: Path, app: FastAPI, clock: Clock, twin: dict[str, str]
):
    [waiting] = _seed(
        data_dir,
        Offer(
            user_id=1,
            url=f"{SITE}/again",
            title="AI Engineer",
            company=BRIGHTLAKE,
            state="triaged",
            closed_checked_at=datetime(2026, 11, 20, 10, 0),  # its page is not read again
        ),
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        _scanner(client).wait()  # the profile is read: its rules are not applied again
        first = _read(data_dir, waiting)
        assert (first.state, first.screened_rule) == ("triaged", None)
        _twin_of(data_dir, "AI Engineer (H/F)", **twin)
        clock.now += timedelta(minutes=11)
        assert client.post("/api/scan").status_code == 202
        _scanner(client).wait()

    offer = _read(data_dir, waiting)
    assert (offer.state, offer.screened_rule) == ("screened_out", "already_applied")


def test_a_described_twin_is_set_aside_after_its_triage(
    data_dir: Path, app: FastAPI, backend: FakeBackend
):
    _twin_of(data_dir, "AI Engineer", application="sent")

    offer = _scanned(data_dir, app, state="described", description="Python, SQL, Paris.")

    assert len(backend.specs) == 1  # Triage ran: the rule came after it
    assert (offer.state, offer.screened_rule) == ("screened_out", "already_applied")
