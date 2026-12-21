"""Review (« Relecture »): fresh-context Sonnet checks the filled form before the form gate, and
a copilot application's before the candidate's send, which it never holds back (ADR 0016).

review_form() compares what is sent against the offer, validated facts (ADR 0008), checked and
held base answers: the filled fields, and the CV and cover letter attached. What code flags in
them is applai.form.review.problems'. No tools, never sends (ADR 0003). A form
filled again is reviewed again, from reviewed (applai.api.browser). A reviewed form whose
letter's slot holds no letter drafted, on a page the form_filler met past those read, moves back
to form_captured: Drafting writes the letter, the page's own answers gate plans the fill again.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, field_serializer
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner
from applai.form.choice_answers import asked, held
from applai.form.fill_files import Slot
from applai.form.review import agent
from applai.form.review.problems import (
    ReviewedField,
    ReviewProblem,
    attachments,
    code_problems,
    merged_fields,
    street_asked,
)
from applai.form.sent import SentAnswers, sent_answers, sent_slots
from applai.models import Application, DraftAnswer, Offer, SendCorrection
from applai.offers.triage import prompt_facts
from applai.orchestrator import SENT_STATES, Actor, ApplicationState, move
from applai.profile import Profile
from applai.texts.cv import CvError
from applai.texts.draft.fields import drafted_fields, last_page, page_range
from applai.texts.drafting import (
    COVER_LETTER,
    AnswerStatus,
    Draft,
)
from applai.watch.scan import Clock

SCREENSHOT = "filled.png"
# A gate the caller hands Review: it runs with the open session, on the application just moved
# to reviewed, in that move's transaction, at the time (UTC, no time zone) the clock gives.
Gate = Callable[[Session, Application, datetime], None]
# Review started in the background, as a stage's caller hands it on (applai.pipeline).
Review = Callable[[Engine, Path, AgentRunner, int, Clock], None]


class ReviewError(Exception):
    """An application could not be reviewed. Holds no candidate data."""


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
    cv_warning: str | None = None  # of the CV Filling rendered (applai.texts.cv_tailoring)
    sent_files: list[Slot] = []  # the PDFs kept of an application sent outside (applai.form.sent)
    answers: SentAnswers | None = None  # likewise, the answers sent
    # Fast apply (ADR 0012): when it was turned on, in UTC, and the code of what stopped it.
    fast_apply_at: datetime | None = None
    fast_apply_stopped: str | None = None

    @field_serializer("fast_apply_at")
    def _utc(self, value: datetime | None) -> str | None:
        return None if value is None else value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def review_form(
    runner: AgentRunner,
    database: Engine,
    data_dir: Path,
    application_id: int,
    profile: Profile,
    clock: Clock,
    draft: Draft | None = None,
    gate: Gate | None = None,
) -> list[ReviewProblem]:
    """Review a filled application with fresh-context Sonnet, persist problems, move to reviewed.
    A form filled again (api.browser) is reviewed in reviewed, and stays there. The problems,
    or the error, are written only while the fill reviewed is still the form's (_fill): a fill
    again meanwhile is reviewed on its own. A CV source it cannot read is an error, like the
    model's. gate, if handed in, runs in the same transaction, at the time clock gives; one that
    raises rolls it back and is kept as the error. An application copilot took stays filled,
    its send the candidate's click (ADR 0016): its problems warn in the extension's window, and
    are kept when they come after the send. A letter left to a later page moves the application
    back to form_captured, and draft, if handed in, drafts it. Nothing else follows (ADR 0018)."""
    with Session(database) as session:
        app = session.get_one(Application, application_id)
        if app.state not in (ApplicationState.FILLED, ApplicationState.REVIEWED):
            raise ReviewError(f"Application {application_id} is {app.state}.")
        reviewed = _fill(app)
        offer = session.get_one(Offer, app.offer_id)
        checked = session.scalars(select(DraftAnswer).where(
            DraftAnswer.application_id == application_id,
            DraftAnswer.status.in_([AnswerStatus.ACCEPTED, AnswerStatus.EDITED]),
        ).order_by(DraftAnswer.field_index))  # fmt: skip
        fields = merged_fields(app.fields_to_fill, app.filled_fields, app.fill_plan)
        answers: list[dict[str, Any]] = [{"field_index": a.field_index, "kind": a.kind,
                                          "label": a.label, "text": a.edited_text or a.text}
                                         for a in checked]  # fmt: skip
        payload: dict[str, Any] = {
            "offer": {"title": offer.title, "company": offer.company,
                      "description": offer.description},
            "profile": {
                "identity": profile.identity.for_model(),
                **held(session, app.user_id, profile, [f.value for f in fields]),
                "targets": profile.targets.model_dump(mode="json", exclude_none=True),
                "facts": [{"id": f.id, "text": f.text} for f in prompt_facts(profile)],
            },
            "checked_answers": answers,
            "filled_fields": [f.model_dump(exclude={"drafted", "asked"}) for f in fields],
        }  # fmt: skip
        offer_id, cv_headline, choices = offer.id, app.cv_headline, app.fill_choices
        unread, letter_at = app.unread_fields, drafted_fields(app.fields_to_fill)[1]
        sent_offer = (offer.company, offer.title, offer.description, offer.contract, offer.url)
        letter = next((a["text"] for a in answers if a["kind"] == COVER_LETTER), None)
        language, cv_date = app.copilot_language, app.fill_cv_date

    try:
        attached = attachments(data_dir, profile, fields, sent_offer, cv_headline, letter,
                               language)  # fmt: skip
        payload["attachments"] = attached
        found = code_problems(fields, answers, attached, profile.cv_sources is not None, choices,
                              cv_date, unread, letter_at)  # fmt: skip
        problems, run_id = agent.run(runner, database, offer_id, application_id, payload, found)
    except Exception as error:
        _record(database, application_id, reviewed, error)
        raise

    try:
        with Session(database) as session, session.begin():
            app = session.get_one(Application, application_id)
            if _fill(app) != reviewed:
                raise ReviewError(f"Application {application_id} moved while being reviewed.")
            app.review_problems = [p.model_dump() for p in problems]
            app.review_agent_run_id, app.review_error = run_id, None
            letter_page = False
            if app.copilot_at is None:
                if app.state == ApplicationState.FILLED:
                    move(session, app, ApplicationState.REVIEWED, Actor.REVIEW)
                if letter_page := _no_letter(session, app, letter_at):
                    move(session, app, ApplicationState.FORM_CAPTURED, Actor.FORM_CAPTURE)
                    app.fill_plan = app.fill_again_at = None  # planned again at the page's gate
                elif gate is not None:
                    gate(session, app, clock().astimezone(UTC).replace(tzinfo=None))
    except Exception as error:  # rolled back: the application stays where the fill left it
        _record(database, application_id, reviewed, error)
        raise
    if letter_page and draft is not None:
        draft(database, data_dir, runner, application_id)
    return problems


def _no_letter(session: Session, app: Application, letter_at: int | None) -> bool:
    """Whether the form has a slot for the letter and no letter is drafted: its page is one the
    form_filler met past those read (applai.form.form_filler): the form's last page, the second
    at least. A form read at once, or whose slot is on an earlier page, is none."""
    fields = app.fields_to_fill
    page = last_page(fields)
    if letter_at is None or page is None or page < 2 or letter_at not in page_range(fields, page):
        return False
    letter = select(DraftAnswer.id).where(DraftAnswer.application_id == app.id,
                                          DraftAnswer.kind == COVER_LETTER)  # fmt: skip
    return session.scalar(letter.limit(1)) is None


def _fill(app: Application) -> tuple[Any, ...]:
    """The fill Review reads: its state, fields and count (applai.form.fill_queue.form_filled). A
    copilot application's send does not make it another fill; its drop does."""
    copilot = app.copilot_at is not None
    state = None if copilot and app.state in _COPILOT_REVIEWED else app.state
    return state, app.filled_fields, app.unread_fields, app.fill_count


_COPILOT_REVIEWED = (ApplicationState.FILLED, *SENT_STATES)


def _record(
    database: Engine, application_id: int, reviewed: tuple[Any, ...], error: Exception
) -> None:
    """Keep error as the application's review_error while the fill reviewed is still its own:
    its message when it holds no candidate data, else its type's name."""
    known = isinstance(error, AgentError | ReviewError | CvError)
    with Session(database) as session, session.begin():
        app = session.get_one(Application, application_id)
        if _fill(app) == reviewed:
            app.review_error = str(error) if known else type(error).__name__


def record_failure(database: Engine, application_id: int, error: str) -> None:
    """Keep why Review failed while the application waits for it: filled, or filled again."""
    with Session(database) as session, session.begin():
        app = session.get_one(Application, application_id)
        if app.state in (ApplicationState.FILLED, ApplicationState.REVIEWED):
            app.review_error = error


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
        problems=problems, review_error=app.review_error,
        has_screenshot=screenshot_path(data_dir, app.id) is not None,
        send_authorized=app.send_authorized_at is not None, send_error=app.send_error,
        send_corrections=[SentCorrection(label=c.label, filled=c.filled, sent=c.sent) for c in
                          session.scalars(select(SendCorrection).order_by(SendCorrection.id)
                                          .where(SendCorrection.application_id == app.id))],
        send_read_error=app.send_read_error,
        offer_closed=offer.closed_at is not None,
        fill_error=app.fill_error, fill_again=app.fill_again_at is not None,
        filled_in_chrome=app.read_in_chrome_at is not None,
        cv_warning=app.cv_warning, sent_files=sent_slots(data_dir, app.id),
        answers=sent_answers(data_dir, app.id),
        fast_apply_at=app.fast_apply_at, fast_apply_stopped=app.fast_apply_stopped,
    )  # fmt: skip
