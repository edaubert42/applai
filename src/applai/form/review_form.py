"""Review (« Relecture »): fresh-context Sonnet checks the filled form before the form gate, and
a copilot application's before the candidate's send, which it never holds back (ADR 0016).

review_form() compares what is sent against the offer, validated facts (ADR 0008), checked and
base answers (applai.form.choice_answers.held): the filled fields, and the CV and cover letter
attached. What code flags in them is applai.form.review.problems'. No tools, never sends
(ADR 0003). A form filled again is reviewed again, from reviewed (applai.api.browser). A page the
form_filler met past those read, with a required field or the letter's slot, joins the form
reviewed (applai.form.unread_fields), which moves back to form_captured: Drafting drafts that page,
its own answers gate plans the fill again.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner
from applai.database import hold_write_lock
from applai.form.choice_answers import held
from applai.form.review import agent
from applai.form.review.problems import (
    ReviewProblem,
    attachments,
    code_problems,
    merged_fields,
)
from applai.form.unread_fields import join, joining
from applai.models import NO_FIELD, REVIEW_STOPPED, Application, DraftAnswer, Offer
from applai.offers.triage import prompt_facts
from applai.orchestrator import SENT_STATES, Actor, ApplicationState, move
from applai.profile import Profile
from applai.texts.draft.answer import COVER_LETTER, AnswerStatus
from applai.texts.draft.fields import drafted_fields
from applai.texts.drafting import Draft
from applai.texts.pdf.cv_source import CvError
from applai.watch.scan import Clock

# A gate the caller hands Review: it runs with the open session, on the application just moved
# to reviewed, in that move's transaction, at the time (UTC, no time zone) the clock gives.
Gate = Callable[[Session, Application, datetime], None]
# Review started in the background, as a stage's caller hands it on (applai.pipeline).
Review = Callable[[Engine, Path, AgentRunner, int, Clock], None]


class ReviewError(Exception):
    """An application could not be reviewed. Holds no candidate data."""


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
    """_review, as a stage a takeover waits for: none begins while one is under way."""

    def keep(why: str) -> None:
        record_failure(database, application_id, why)

    with runner.stage(agent.AGENT, application_id, keep):
        return _review(runner, database, data_dir, application_id, profile, clock, draft, gate)


def _review(
    runner: AgentRunner,
    database: Engine,
    data_dir: Path,
    application_id: int,
    profile: Profile,
    clock: Clock,
    draft: Draft | None,
    gate: Gate | None,
) -> list[ReviewProblem]:
    """Review a filled application with fresh-context Sonnet, persist problems, move to reviewed.
    A form filled again (api.browser) is reviewed in reviewed, and stays there. The problems,
    or the error, are written only while the fill reviewed is still the form's (_fill): a fill
    again meanwhile is reviewed on its own. A CV source it cannot read is an error, like the
    model's. gate, if handed in, runs in the same transaction, at the time clock gives; one that
    raises rolls it back and is kept as the error. An application copilot took stays filled,
    its send the candidate's click (ADR 0016): its problems warn in the extension's window, and
    are kept when they come after the send. A later page to answer joins the form, reviewed with
    it, and moves the application back to form_captured, in that same transaction; draft, if
    handed in, then drafts it. Nothing else follows (ADR 0018)."""
    with Session(database) as session:
        app = session.get_one(Application, application_id)
        stopped = (
            app.review_error == REVIEW_STOPPED
        )  # queued before the takeover: a retry clears it
        if stopped or app.state not in (ApplicationState.FILLED, ApplicationState.REVIEWED):
            raise ReviewError(f"Application {application_id} is {app.state}.")
        reviewed = _fill(app)
        offer = session.get_one(Offer, app.offer_id)
        checked = session.scalars(select(DraftAnswer).where(
            DraftAnswer.application_id == application_id,
            DraftAnswer.field_index != NO_FIELD,
            DraftAnswer.status.in_([AnswerStatus.ACCEPTED, AnswerStatus.EDITED]),
        ).order_by(DraftAnswer.field_index))  # fmt: skip
        page = joining(app)
        form = [*app.fields_to_fill, *page]
        fields = merged_fields(form, app.filled_fields, app.fill_plan)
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
        unread, letter_at = app.unread_fields or [], drafted_fields(form)[1]
        sent_offer = (offer.company, offer.title, offer.description, offer.contract, offer.url)
        letter = next((a["text"] for a in answers if a["kind"] == COVER_LETTER), None)
        language, cv_date, cv_contract = app.copilot_language, app.fill_cv_date, app.cv_contract

    try:
        attached = attachments(data_dir, profile, fields, sent_offer, cv_headline, letter,
                               language, cv_contract)  # fmt: skip
        payload["attachments"] = attached
        found = code_problems(fields, answers, attached, profile.cv_sources is not None, choices,
                              cv_date, [f for f in unread if f not in page], letter_at)  # fmt: skip
        problems, run_id = agent.run(runner, database, offer_id, application_id, payload, found)
    except Exception as error:
        _record(database, application_id, reviewed, error)
        raise

    try:
        with Session(database) as session, session.begin():
            hold_write_lock(session)  # a fill again stored meanwhile is read, not replaced
            app = session.get_one(Application, application_id)
            if _fill(app) != reviewed:
                raise ReviewError(f"Application {application_id} moved while being reviewed.")
            app.review_problems = [p.model_dump() for p in problems]
            app.review_agent_run_id, app.review_error = run_id, None
            app.form_agent_error = app.form_agent_reason = None  # a read again's (move does not)
            if app.copilot_at is None:
                if app.state == ApplicationState.FILLED:
                    move(session, app, ApplicationState.REVIEWED, Actor.REVIEW)
                if page:
                    join(app)
                    move(session, app, ApplicationState.FORM_CAPTURED, Actor.FORM_CAPTURE)
                    # planned again at the page's gate; a fill again asked meanwhile ends
                    app.fill_plan = app.fill_again_at = app.fill_error = None
                elif gate is not None:
                    gate(session, app, clock().astimezone(UTC).replace(tzinfo=None))
    except Exception as error:  # rolled back: the application stays where the fill left it
        _record(database, application_id, reviewed, error)
        raise
    if page and draft is not None:
        draft(database, data_dir, runner, application_id, None)
    return problems


def _fill(app: Application) -> tuple[Any, ...]:
    """The fill Review reads: its state, fields and count (applai.form.fill_queue.form_filled). A
    copilot application's send does not make it another fill; its drop and its takeover do."""
    copilot = app.copilot_at is not None
    state = None if copilot and app.state in _COPILOT_REVIEWED else app.state
    return state, app.filled_fields, app.unread_fields, app.fill_count, app.copilot_taken_over_at


_COPILOT_REVIEWED = (ApplicationState.FILLED, *SENT_STATES)


def _record(
    database: Engine, application_id: int, reviewed: tuple[Any, ...], error: Exception
) -> None:
    """Keep error as the application's review_error while the fill reviewed is still its own:
    its message when it holds no candidate data, else its type's name."""
    known = isinstance(error, AgentError | ReviewError | CvError)
    with Session(database) as session, session.begin():
        hold_write_lock(session)  # a takeover that ended this run is read, not written over
        app = session.get_one(Application, application_id)
        if _fill(app) == reviewed:
            app.review_error = str(error) if known else type(error).__name__


def record_failure(database: Engine, application_id: int, error: str) -> None:
    """Keep why Review failed while the application waits for it: filled, or filled again, and not
    once a takeover stopped it."""
    with Session(database) as session, session.begin():
        hold_write_lock(session)
        app = session.get_one(Application, application_id)
        waits = app.state in (ApplicationState.FILLED, ApplicationState.REVIEWED)
        if waits and app.review_error != REVIEW_STOPPED:
            app.review_error = error
