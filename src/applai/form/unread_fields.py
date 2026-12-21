"""The fields the form_filler met past those the form_reader read (applai.form.form_filler), and
the field of an entry a site opened from the CV and left in error, which the form_filler could
not cancel, on any page: their schema, the check before they are stored, and the page of them
that joins the form when it holds the letter's slot. Review flags each (applai.form.review_form).
"""

from typing import Any

from applai.models import Application
from applai.texts.capture import MAX_LABEL
from applai.texts.draft.fields import drafted_fields
from applai.texts.form_reader import SCHEMA as READ_SCHEMA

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
    """The fields the agent met past the last page of fields (1 for a form read at once), and
    those of entries the site left in error, on any page; or None when another is on a page
    read or they go back a page: code cannot store them."""
    last = max((field.get("page", 1) for field in fields), default=1)
    pages = [field["page"] for field in unread if "error" not in field]
    return unread if all(page > last for page in pages) and pages == sorted(pages) else None


def letter_page_read(
    application: Application, unread: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Add the first page of unread to the form's fields, and to the fields to fill, when the
    letter's slot is there and the form had none (drafted_fields), each field read before on its
    page, 1 for a form read at once; never for copilot, whose candidate fills the tab. The
    fields left unread. An entry the site left in error never joins the form."""
    read = application.form_fields or []
    met = [field for field in unread if "error" not in field]
    page = [field for field in met if field["page"] == met[0]["page"]] if met else []
    paged = [{"page": 1, **field} for field in read]
    letter = drafted_fields([*paged, *page])[1]
    if (application.copilot_at is not None or drafted_fields(read)[1] is not None
            or letter is None or letter < len(read)):  # fmt: skip
        return unread
    application.form_fields = [*paged, *page]
    if application.fill_fields is not None:  # as the plan and the fill index them
        application.fill_fields = [*({"page": 1, **f} for f in application.fill_fields), *page]
    return [field for field in unread if field not in page]
