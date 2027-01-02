"""The day an old workflow offer was sent, as the sync reads it from its Notion row."""

from datetime import date
from pathlib import Path

from fake_notion import ANALYST, DATA_ENGINEER, NOTION_YAML, FakeNotion, notion_row
from fake_notion import data_dir as data_dir  # fixture
from fake_notion import notion as notion  # fixture
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.models import Offer
from applai.watch.notion import sync_notion


def test_the_sync_keeps_the_day_a_row_was_sent_and_never_loses_it(
    engine: Engine, data_dir: Path, notion: FakeNotion
):
    def sync(sent_date: str | None) -> tuple[int, dict[str, date | None]]:
        """How many offers a sync of this date updates, and the day each offer then has."""
        notion.rows[0] = notion_row(
            DATA_ENGINEER, "Data engineer", "Brindille Logistique", "Refus", sent_date=sent_date
        )
        with Session(engine) as session, session.begin():
            updated = sync_notion(session, base_url=notion.url).updated
            days = {offer.url: offer.notion_sent_on for offer in session.scalars(select(Offer))}
        return updated, days

    # notion.yaml names no sent_date.
    assert sync("2026-11-10") == (0, {DATA_ENGINEER: None, ANALYST: None})

    # An offer already there gets its day too; a time keeps the day as written in Notion.
    (data_dir / "notion.yaml").write_text(f"{NOTION_YAML}  sent_date: Date\n")
    assert sync("2026-11-10") == (1, {DATA_ENGINEER: date(2026, 11, 10), ANALYST: None})
    kept = {DATA_ENGINEER: date(2026, 11, 12), ANALYST: None}
    assert sync("2026-11-12T00:30:00.000+01:00") == (1, kept)

    for emptied in ("", None):  # the date cleared, then its column renamed
        assert sync(emptied) == (0, kept)
