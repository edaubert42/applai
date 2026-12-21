"""What the tests of the cover letter's layout share: a checked letter, its fill, its PDF."""

import io
from datetime import datetime
from pathlib import Path

from pivoine_filling import (
    IDENTITY,
    LETTER_FILE,
    NOON,
    QUESTION,
    answered_application,
    stored_application,
)
from pypdf import PdfReader
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.form.filling import plan_fill
from applai.models import DraftAnswer, Offer
from applai.profile import load_profile

ENGLISH = "We are looking for a data engineer to build the pipelines of our team, with you."


def checked_letter(
    engine: Engine, description: str | None, letter: str, url: str | None = None
) -> int:
    """A Pivoine Analytics application, its letter checked as `letter`: its id."""
    application_id = answered_application(engine, [*IDENTITY, QUESTION, LETTER_FILE])
    with Session(engine) as session, session.begin():
        offer = session.get_one(Offer, stored_application(engine, application_id).offer_id)
        offer.description = description
        offer.url = url or offer.url
        answer = session.query(DraftAnswer).filter_by(kind="cover_letter").one()
        answer.edited_text = letter
    return application_id


def plan_letter(data_dir: Path, engine: Engine, application_id: int, now: datetime = NOON) -> None:
    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id,
              load_profile(data_dir), clock=lambda: now)  # fmt: skip


def letter_pdf(data_dir: Path, application_id: int) -> PdfReader:
    path = data_dir / "applications" / str(application_id) / "cover_letter.pdf"
    return PdfReader(io.BytesIO(path.read_bytes()))


def in_order(text: str, *parts: str) -> None:
    """Each part is in the text, after the one before it."""
    position = 0
    for part in parts:
        found = text.find(part, position)
        assert found >= 0, f"{part!r} is missing or out of order"
        position = found + len(part)
