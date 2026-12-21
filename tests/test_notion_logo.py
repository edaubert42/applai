"""An offer whose company changes through Notion takes the new company's logo (#1146), against a
fake Notion, on a real database and a real logos/ folder."""

from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_notion import (  # type: ignore[import-not-found]
    ANALYST,
    FakeNotion,
    _row,  # pyright: ignore[reportPrivateUsage]
)
from test_notion import data_dir as data_dir  # type: ignore[import-not-found]  # fixture
from test_notion import notion as notion  # type: ignore[import-not-found]  # fixture

from applai.models import Offer
from applai.watch.notion import sync_notion


def _logo_after_sync(
    engine: Engine, notion: FakeNotion, data_dir: Path, company: str, logo_files: tuple[str, ...]
) -> str | None:
    """The logo of the offer stored under « Paris » with paris.png, once Notion names a company."""
    logos = data_dir / "logos"
    logos.mkdir()
    for name in ("paris.png", *logo_files):
        (logos / name).write_bytes(b"\x89PNG\r\n\x1a\nfictional-" + name.encode())
    with Session(engine) as session:
        session.add(
            Offer(user_id=1, url=ANALYST, title="Analyste", company="Paris", logo="paris.png")
        )
        session.commit()
    notion.rows = [_row(ANALYST, "Analyste", company, "Entretien")]

    with Session(engine) as session:
        sync_notion(session, base_url=notion.url)
        session.commit()

    with Session(engine) as session:
        return session.scalars(select(Offer.logo)).one()


@pytest.mark.parametrize(
    ("company", "logo_files", "logo"),
    [
        ("Northwind", ("northwind.png",), "northwind.png"),
        ("Northwind", (), None),
        ("Paris", ("northwind.png",), "paris.png"),
    ],
    ids=["new-company-has-a-logo", "new-company-has-none", "company-unchanged"],
)
def test_the_logo_follows_the_company_notion_names(
    engine: Engine,
    notion: FakeNotion,
    data_dir: Path,
    company: str,
    logo_files: tuple[str, ...],
    logo: str | None,
):
    assert _logo_after_sync(engine, notion, data_dir, company, logo_files) == logo
