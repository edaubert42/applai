"""The day an old workflow offer was sent, as the sync reads it from its Notion row."""

from datetime import date
from pathlib import Path
from typing import Any

from fake_notion import ANALYST, DATA_ENGINEER, NOTION_YAML, FakeNotion, notion_row
from fake_notion import data_dir as data_dir  # fixture
from fake_notion import notion as notion  # fixture
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.models import Offer
from applai.watch.notion import SyncReport, sync_notion


def _sync(engine: Engine, notion: FakeNotion) -> SyncReport:
    with Session(engine) as session:
        report = sync_notion(session, base_url=notion.url)
        session.commit()
    return report


def test_the_sync_keeps_the_day_a_row_was_sent_and_never_loses_it(
    engine: Engine, data_dir: Path, notion: FakeNotion
):
    def days() -> dict[str, date | None]:
        with Session(engine) as session:
            return {offer.url: offer.notion_sent_on for offer in session.scalars(select(Offer))}

    def row(sent_date: str | None) -> dict[str, Any]:
        return notion_row(
            DATA_ENGINEER, "Data engineer", "Brindille Logistique", "Refus", sent_date=sent_date
        )

    notion.rows[0] = row("2026-11-10")
    _sync(engine, notion)
    assert days() == {DATA_ENGINEER: None, ANALYST: None}  # notion.yaml names no sent_date

    # An offer already there gets its day too; a time keeps the day as written in Notion.
    (data_dir / "notion.yaml").write_text(f"{NOTION_YAML}  sent_date: Date\n")
    assert _sync(engine, notion).updated == 1
    assert days() == {DATA_ENGINEER: date(2026, 11, 10), ANALYST: None}
    notion.rows[0] = row("2026-11-12T00:30:00.000+01:00")
    _sync(engine, notion)
    assert days()[DATA_ENGINEER] == date(2026, 11, 12)

    for emptied in ("", None):  # the date cleared, then its column renamed
        notion.rows[0] = row(emptied)
        assert _sync(engine, notion).updated == 0
        assert days()[DATA_ENGINEER] == date(2026, 11, 12)
