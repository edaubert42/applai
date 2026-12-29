"""What the Review screen reads of an application: its filled fields, the problems Review found,
the send's corrections and where the fill's screenshot is kept. read_review() is the one read
(api.form serves it); form_filler and demo_fill write the screenshot under SCREENSHOT."""

from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, field_serializer
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.form.choice_answers import asked
from applai.form.fill_files import SCREENSHOT, Slot
from applai.form.review.problems import ReviewedField, ReviewProblem, merged_fields, street_asked
from applai.form.sent import SentAnswers, sent_answers, sent_slots
from applai.models import REVIEW_STOPPED, Application, Offer, SendCorrection
from applai.texts.draft.fields import drafted_fields


class NotFound(Exception):
    """No application with this id for this user."""


class SentCorrection(BaseModel):
    """A field changed in the tab before the extension sent it; sent none: not read (#556)."""

    label: str
    filled: str
    sent: str | None


class FillChoice(BaseModel):
    """The form_filler's pick on a choice field and what it rests on, as sent; blank: none; the
    candidate's, in Review: rests on candidate (applai.form.choice_answers)."""

    field: int
    label: str
    options: list[str] | None
    rests_on: str | None
    text: str | None
    asked: list[str] | None = None  # the field's own options, when the candidate answers it


class FormReview(BaseModel):
    application_id: int
    offer_id: int
    title: str
    company: str
    url: str
    form_url: str | None
    state: str
    fields: list[ReviewedField]
    choices: list[FillChoice] | None = None  # none kept by a fill before the form_filler's picks
    problems: list[ReviewProblem] | None
    review_error: str | None
    has_screenshot: bool
    send_authorized: bool = False
    send_error: str | None = None
    send_corrections: list[SentCorrection] = []
    send_read_error: str | None = None  # the tab was not read before the send
    offer_closed: bool = False  # the site closed it after it was accepted (applai.offers.closed)
    fill_error: str | None = None  # why the last fill, or fill again, failed (applai.api.browser)
    fill_again: bool = False  # asked, and the extension has not reported it yet
    filled_in_chrome: bool = False  # by the agent in Chrome (applai.form.form_filler)
    copilot_tab_closed: bool = False  # the candidate's tab: applAI cannot open it (ADR 0014)
    cv_warning: str | None = None  # of the CV Filling rendered (applai.texts.cv_tailoring)
    sent_files: list[Slot] = []  # the PDFs kept of an application sent outside (applai.form.sent)
    answers: SentAnswers | None = None  # likewise, the answers sent
    # Fast apply (ADR 0012): when it was turned on, in UTC, and the code of what stopped it.
    fast_apply_at: datetime | None = None
    fast_apply_stopped: str | None = None

    @field_serializer("fast_apply_at")
    def _utc(self, value: datetime | None) -> str | None:
        return None if value is None else value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def screenshot_path(data_dir: Path, application_id: int) -> Path | None:
    """The stored PNG screenshot for an application, or None when absent."""
    path = data_dir / "applications" / str(application_id) / SCREENSHOT
    return path if path.is_file() else None


def read_review(session: Session, user_id: int, application_id: int, data_dir: Path) -> FormReview:
    """Return an application's filled fields and review problems."""
    app = session.get(Application, application_id)
    if app is None or app.user_id != user_id:
        raise NotFound(f"no application {application_id}")
    offer = session.get_one(Offer, app.offer_id)
    raw = app.review_problems
    problems = None if raw is None else [ReviewProblem.model_validate(p) for p in raw]
    fields = merged_fields(app.fields_to_fill, app.filled_fields, app.fill_plan)
    questions, letter = drafted_fields(app.fields_to_fill)  # the add-another copies are none
    for index, field in enumerate(fields):
        field.drafted = "letter" if index == letter else "question" if index in questions else None
    for index in street_asked(app, fields):
        fields[index].asked = True
    return FormReview(
        application_id=app.id, offer_id=offer.id, title=offer.title, company=offer.company,
        url=offer.url, form_url=app.form_url, state=app.state,
        fields=fields,
        choices=None if app.fill_choices is None else [
            FillChoice.model_validate({**choice, "asked": asked(app, choice)})
            for choice in app.fill_choices],
        problems=problems,
        review_error=None if app.review_error == REVIEW_STOPPED else app.review_error,
        has_screenshot=screenshot_path(data_dir, app.id) is not None,
        send_authorized=app.send_authorized_at is not None, send_error=app.send_error,
        send_corrections=[SentCorrection(label=c.label, filled=c.filled, sent=c.sent) for c in
                          session.scalars(select(SendCorrection).order_by(SendCorrection.id)
                                          .where(SendCorrection.application_id == app.id))],
        send_read_error=app.send_read_error,
        offer_closed=offer.closed_at is not None,
        fill_error=app.fill_error, fill_again=app.fill_again_at is not None,
        filled_in_chrome=app.read_in_chrome_at is not None,
        copilot_tab_closed=app.copilot_tab_closed,
        cv_warning=app.cv_warning, sent_files=sent_slots(data_dir, app.id),
        answers=sent_answers(data_dir, app.id),
        fast_apply_at=app.fast_apply_at, fast_apply_stopped=app.fast_apply_stopped,
    )  # fmt: skip
