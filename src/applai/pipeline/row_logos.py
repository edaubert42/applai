"""The last step of a scan: the Notion row of a sent application that has no icon gets its
company's logo, found after the send (applai.pipeline.scan_reads reads Glassdoor's meanwhile).

Only the icon is written, never a property, and one the row gets meanwhile stays. An offer several
rows match is left alone: none is surely its own. A row that fails does not stop the others:
LOGOS_NOT_WRITTEN goes on the scan, where the owner sees it, and the row, still without an icon,
is tried again at the next scan, as are those a stopped scan leaves.
"""

import os
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.models import LOCAL_USER_ID, Application, Offer
from applai.notion import client
from applai.notion.client import NotionError
from applai.notion.config import CONFIG_FILE, load_config
from applai.orchestrator import SENT_STATES
from applai.watch.notion import (
    LOGOS_NOT_WRITTEN,
    TOKEN_VARIABLE,
    logo_file,
    rows_of,
)
from applai.watch.page.logos import LOGOS_DIR, cached_logo


def fill_logos(database: Engine, data_dir: Path, stopped: Callable[[], bool]) -> list[str]:
    """Write the missing logos until the scan is stopped; the errors to record on it. Never
    raises; a quiet no-op without APPLAI_NOTION_TOKEN or notion.yaml."""
    token = os.environ.get(TOKEN_VARIABLE, "").strip()
    if stopped() or not token or not (data_dir / CONFIG_FILE).is_file():
        return []
    try:
        written = _fill(database, data_dir, token, stopped)
    except Exception:  # NotionError or a database error: nothing more is written
        written = False
    return [] if written else [LOGOS_NOT_WRITTEN]


def _fill(database: Engine, data_dir: Path, token: str, stopped: Callable[[], bool]) -> bool:
    """Whether no row failed."""
    with Session(database) as session:
        sent = session.scalars(
            select(Offer)
            .join(Application, Application.offer_id == Offer.id)
            .where(Offer.user_id == LOCAL_USER_ID, Application.state.in_(SENT_STATES))
        ).all()
    logos = data_dir / LOGOS_DIR
    files = [(o, logo_file(data_dir, o.logo or cached_logo(o.company, logos))) for o in sent]
    if not any(file for _, file in files):
        return True
    config, written = load_config(data_dir), True
    pages = client.query(config.database_id, token)
    for offer, file in files:
        rows = rows_of(pages, config.properties, offer.url, offer.company, offer.title)
        if file is None or len(rows) != 1 or rows[0].get("icon"):
            continue
        if stopped():
            break
        try:
            icon = client.upload_file(*file, token)
            if not client.has_icon(rows[0], token):
                client.update_page(rows[0], {"icon": icon}, token)
        except NotionError:
            written = False
    return written
