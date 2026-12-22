"""The fields the form_filler met past those the form_reader read (applai.form.form_filler), and
the field of an entry a site opened from the CV and left in error, which the form_filler could
not cancel, on any page: their schema, the check before they are stored, and the page of them
that joins the form once Review read the fill (joining, join): the candidate answers it at its
own answers gate. Review flags each of the others (applai.form.review_form).
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.form.review.agent import AGENT
from applai.models import AgentRun, Application
from applai.text import fold
from applai.texts.capture import MAX_LABEL
from applai.texts.draft.fields import drafted_fields
from applai.texts.form_reader import SCHEMA as READ_SCHEMA
from applai.trace import RUNNING

# As the reader's fields; the field of an entry the site left in error has the page's error.
_READ = READ_SCHEMA["properties"]["fields"]
_ERROR = {"type": "string", "minLength": 1, "maxLength": MAX_LABEL}
SCHEMA = {
    **_READ,
    "items": {**_READ["items"], "properties": {**_READ["items"]["properties"], "error": _ERROR}},
}


def checked(
    unread: list[dict[str, Any]], fields: list[dict[str, Any]]
) -> list[dict[str, Any]] | None:
    """The fields the agent met on pages none of fields is on (page 1 is read, for a form read at
    once), and those of entries the site left in error, on any page; or None when another is on
    a page read or they go back a page: code cannot store them."""
    read = {field.get("page", 1) for field in fields} | {1}
    pages = [field["page"] for field in unread if "error" not in field]
    return unread if read.isdisjoint(pages) and pages == sorted(pages) else None


def joining(application: Application) -> list[dict[str, Any]]:
    """The one page of unread_fields that joins the form: the first met when it holds the letter's
    slot and the form had none (drafted_fields), else the first with a required field, whatever
    its kind; its optional fields too. None for copilot, whose candidate fills the tab, and never
    an entry the site left in error."""
    if application.copilot_at is not None:
        return []
    read = application.form_fields or []
    met = [field for field in application.unread_fields or [] if "error" not in field]
    pages = [[f for f in met if f["page"] == n] for n in dict.fromkeys(f["page"] for f in met)]
    if pages and drafted_fields(read)[1] is None:
        letter = drafted_fields([*read, *pages[0]])[1]
        if letter is not None and letter >= len(read):
            return pages[0]
    asking = [page for page in pages if any(field["required"] for field in page)]
    return asking[0] if asking else []


def join(application: Application) -> None:
    """Add the joining page to the form's fields, and to the fields to fill, each field read
    before on its page, 1 for a form read at once. The other pages stay unread."""
    page = joining(application)
    application.form_fields = [*_paged(application.form_fields or []), *page]
    if application.fill_fields is not None:  # as the plan and the fill index them
        application.fill_fields = [*_paged(application.fill_fields), *page]
    application.unread_fields = [f for f in application.unread_fields or [] if f not in page]


def _paged(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"page": 1, **field} for field in fields]


def merged(
    session: Session, application: Application, unread: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """What a fill met (unread), to store. A form filled again while Review reads the fill before
    keeps its joining page: its fields this one did not list, by page and label. Not once that
    Review ended, failed or was cut by a restart (applai.trace.interrupt_runs)."""
    if application.fill_again_at is None or application.review_error is not None:
        return unread
    reviews = select(AgentRun.id).where(AgentRun.application_id == application.id)
    running = reviews.where(AgentRun.agent == AGENT, AgentRun.outcome == RUNNING)
    if session.scalar(running.limit(1)) is None:
        return unread
    listed = {(field["page"], fold(field["label"])) for field in unread}
    missed = [f for f in joining(application) if (f["page"], fold(f["label"])) not in listed]
    return sorted([*missed, *unread], key=lambda field: field["page"])
