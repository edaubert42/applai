"""An old workflow offer whose page cannot be read: set aside once it failed MAX_PAGE_FAILURES
times (an applAI offer falls back on its alert's fields, this one has none), or at once when its
URL is no http(s) URL. The Notion statuses of the offers the scan does not read."""

from pathlib import Path

from sqlalchemy import update
from sqlalchemy.orm import Session

from applai.models import Offer, OfferOrigin
from applai.notion.client import NotionError
from applai.notion.config import load_config
from applai.watch.aside import UNREADABLE, set_aside
from applai.watch.details import MAX_PAGE_FAILURES
from applai.watch.notion import applied_statuses

NOT_HTTP = "its URL is not an http(s) URL"


def unread_statuses(data_dir: Path | str) -> tuple[str, ...]:
    """The Notion statuses of the old workflow offers the scan does not read: the ones that say
    the candidate applied (applied_statuses) and notion.yaml's archived_statuses."""
    try:
        archived = load_config(data_dir).archived_statuses
    except NotionError:  # the sync reports it where the candidate sees it
        archived = ()
    return (*applied_statuses(data_dir), *archived)


def page_failed(session: Session, offer: Offer) -> bool:
    """Count a failed page, never losing another run's failure, and set an old workflow offer
    aside at the last one allowed, keeping its detail_error; whether it was. Does not commit."""
    session.execute(
        update(Offer).where(Offer.id == offer.id).values(page_failures=Offer.page_failures + 1)
    )
    session.refresh(offer, ["page_failures"])
    if offer.origin != OfferOrigin.OLD_WORKFLOW or offer.page_failures < MAX_PAGE_FAILURES:
        return False
    set_aside(session, offer, UNREADABLE)
    return True


def not_http(session: Session, offer: Offer) -> bool:
    """Set an old workflow offer whose URL is no http(s) URL aside; whether it was."""
    http = offer.url.lower().startswith(("http://", "https://"))
    if offer.origin != OfferOrigin.OLD_WORKFLOW or http:
        return False
    offer.detail_error = NOT_HTTP
    set_aside(session, offer, UNREADABLE)
    return True
