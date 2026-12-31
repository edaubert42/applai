"""On copilot, code follows the form's URL step, once (ADR 0019, #1090).

An offer page whose form is one step away (a « Postuler » or « Je suis intéressé(e) » link to
another URL, or to a step of the same page, `…#declareStep1`) holds no form when the extension
reads it (applai.apply.code_fill). Its application waits while the form's URL step runs
(applai.texts.capture: find_form, or the extension's fetch of the offer's page). Then, once,
code moves the locked tab to the form's URL when it is not the page read, else to the read's
« Postuler » link, on the hosts the tab's lock allows (applai.chrome.settings.allowed_hosts),
and reads the page there; it never clicks. copilot_step_at keeps it to once per tab given (ADR
0028), set in the caller's transaction, under the database's write lock: a read again, an
overlapping one, or one after a new click in that tab, goes to the form_reader, as a read with no
step to follow does.

It also tells the pages the candidate turned themselves before applAI filled them (ADR 0024).
"""

from datetime import datetime
from itertools import groupby
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from applai.chrome.settings import allowed_hosts
from applai.models import Application, Offer
from applai.texts.capture import WAITING


def waits(app: Application) -> bool:
    """Whether the form's URL step still runs: no form's URL, and no error or one waiting."""
    return app.form_url is None and app.form_url_error in (None, *WAITING)


def on_lock_hosts(session: Session, app: Application, url: str) -> bool:
    """Whether url is on the hosts the copilot tab's lock allows."""
    try:
        hosts = allowed_hosts(app.form_url, session.get_one(Offer, app.offer_id).url, True)
    except ValueError:  # a URL that is not a web page's: the lock has no host either
        return False
    return urlsplit(url).hostname in hosts


def step(
    session: Session, app: Application, url: str, apply_href: str | None, now: datetime
) -> str | None:
    """The URL code moves the tab to, from the page read at url, its « Postuler » apply_href,
    copilot_step_at set at now; None once followed, or with none on the lock's hosts."""
    target = app.form_url if app.form_url != url else apply_href
    if app.copilot_step_at is not None or target is None or target == url:
        return None
    if not on_lock_hosts(session, app, target):
        return None
    app.copilot_step_at = now
    return target


def _pages(fields: list[dict[str, Any]]) -> list[set[str]]:
    """The labels of each page of the form read, in order."""
    pages = groupby(fields, key=lambda field: field.get("page", 1))
    return [{field["label"] for field in on} for _, on in pages]


def shows(fields: list[dict[str, Any]], labels: set[str]) -> bool:
    """Whether a page with these labels is the form's last one, which code fills: it has each of
    its labels."""
    return all(page <= labels for page in _pages(fields)[-1:])


def skipped(app: Application) -> bool:
    """Whether the candidate turned a page of the form code never read."""
    pages = _pages(app.form_fields or [])
    left = [{field["label"] for field in page["fields"]} for page in app.copilot_fields or []]
    return any(not any(page <= labels for page in pages) for labels in left)
