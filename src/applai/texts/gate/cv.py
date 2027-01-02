"""What the candidate decides on the CV at the answers gate: a label at the "cv" level (ADR 0004).

A change of the CV's tailoring (applai.texts.cv_tailoring) is accepted, edited or rejected, its
title line replaced, its photo set to with or without; each decision is a label, a correction when
it differs from what the agent drafted. Functions write in the caller's session and do not commit.
"""

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.headline import HEADLINE_CODES
from applai.models import Application, CvChange, Label, Offer
from applai.orchestrator import ApplicationState
from applai.profile import Profile
from applai.text import word_diff
from applai.texts.cv_tailoring import headline_problem, title_line_problem
from applai.texts.draft.answer import AnswerStatus
from applai.texts.drafting import drafts_open, gate_page
from applai.texts.gate.decision import (
    STATUS,
    AnswerDecision,
    AnswerRequest,
    CitedFact,
    GateRefused,
    NotFound,
    owned_application,
)

CV_LEVEL = "cv"


class CvChangeView(BaseModel):
    id: int
    op: str  # reorder, reword, drop or intro
    path: str
    old_text: str  # an intro's: the contract's
    new_text: str | None  # as drafted; none for a drop
    edited_text: str | None
    old_items: list[str] | None  # a reorder's list, before and after
    new_items: list[str] | None
    facts: list[CitedFact]  # a reword's or an intro's
    status: AnswerStatus


def cv_changes(session: Session, application_id: int) -> list[CvChange]:
    query = select(CvChange).where(CvChange.application_id == application_id)
    return list(session.scalars(query.order_by(CvChange.id)))


def cv_change_view(change: CvChange, profile: Profile) -> CvChangeView:
    """A CV change as the candidate reads it: a reorder's lists, the text of a reword's facts."""
    facts = {fact.id: fact.text for fact in profile.facts}
    reorder = change.op == "reorder"
    return CvChangeView(
        id=change.id, op=change.op, path=change.path, old_text=change.old_text,
        new_text=change.new_text, edited_text=change.edited_text,
        old_items=json.loads(change.old_text) if reorder else None,
        new_items=json.loads(change.new_text or "[]") if reorder else None,
        facts=[CitedFact(id=i, text=facts.get(i)) for i in change.facts],
        status=AnswerStatus(change.status),
    )  # fmt: skip


class HeadlineRequest(BaseModel):
    """The candidate's own title line for the CV."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(max_length=200)


class PhotoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    photo: Literal["with", "without"]


def cv_draft(session: Session, user_id: int, aid: int, copilot: bool = False) -> Application:
    """The application, drafted, its CV decided at this gate, for a decision on its CV; with
    copilot, one copilot took passes too till sent or dropped (its headline, #1095)."""
    application = owned_application(session, user_id, aid)
    if copilot and application.copilot_at is not None and drafts_open(application, copilot):
        return application
    if application.state != ApplicationState.DRAFTED:
        why = f"Application {aid} is {application.state}, not drafted."
        raise GateRefused(why, "refused_texts_closed")
    if gate_page(session, application) is not None:
        why = f"Application {aid}'s CV was checked at an earlier gate."
        raise GateRefused(why, "refused_texts_closed")
    return application


def _tailored_draft(session: Session, user_id: int, application_id: int) -> Application:
    """The application, drafted and with a CV tailoring, for a decision on its CV."""
    application = cv_draft(session, user_id, application_id)
    if application.cv_photo is None:
        raise GateRefused(f"Application {application_id} has no CV tailoring.")
    return application


def cv_label(application: Application, decision: str, correction: bool, **more: Any) -> Label:
    return Label(user_id=application.user_id, offer_id=application.offer_id,
                 application_id=application.id, level=CV_LEVEL, decision=decision, reasons=[],
                 correction=correction, **more)  # fmt: skip


def decide_cv_change(
    session: Session, user_id: int, application_id: int, change_id: int, request: AnswerRequest
) -> CvChange:
    """Record the candidate's decision on a CV change as a label, and set its status.

    Only a reword and an intro have a text to edit; a rejected intro gives back the contract's.
    A decision can be changed until the answers gate closes. Raises NotFound, and GateRefused
    when the application is not drafted or the edit is not of a reword nor an intro.
    """
    application = _tailored_draft(session, user_id, application_id)
    change = session.get(CvChange, change_id)
    if change is None or change.application_id != application.id:
        raise NotFound(change_id)
    if request.decision == AnswerDecision.EDIT and change.op not in ("reword", "intro"):
        raise GateRefused(
            f"Change {change_id} is a {change.op}: only a reword and an intro have a text."
        )
    edited = request.text.strip() if request.text else None
    change.status, change.edited_text = STATUS[request.decision], edited
    diff = word_diff(change.new_text or "", edited) if edited else None
    session.add(cv_label(application, STATUS[request.decision],
                         request.decision != AnswerDecision.ACCEPT, note=request.reason,
                         diff=diff))  # fmt: skip
    session.flush()
    return change


def edit_cv_headline(
    session: Session, user_id: int, application_id: int, request: HeadlineRequest,
    data_dir: Path, profile: Profile,
) -> Application:  # fmt: skip
    """Replace the CV's title line with the candidate's, a correction. The rules the agent's
    headline obeys hold, one line on the CV among them: GateRefused says which one it breaks.
    An application without a CV tailoring gets one holding only this title line, no photo, as
    the untailored CV: a right title never needs the agent."""
    application = cv_draft(session, user_id, application_id, copilot=True)
    text = request.text.strip()
    offer = session.get_one(Offer, application.offer_id)
    if problem := headline_problem(text, offer.company) or title_line_problem(
        data_dir, profile, offer, application, text
    ):
        raise GateRefused(f"The headline {problem}.", HEADLINE_CODES.get(problem))
    before = application.cv_headline or ""
    if application.cv_photo is None:
        application.cv_photo, application.cv_warning = "without", None
    application.cv_headline = text
    session.add(cv_label(application, AnswerStatus.EDITED, True, diff=word_diff(before, text)))
    session.flush()
    return application


def switch_cv_photo(
    session: Session, user_id: int, application_id: int, request: PhotoRequest
) -> Application:
    """Set the CV's photo choice to with or without: the candidate's, a correction when it
    differs from the choice kept."""
    application = _tailored_draft(session, user_id, application_id)
    session.add(cv_label(application, request.photo, request.photo != application.cv_photo))
    application.cv_photo = request.photo
    session.flush()
    return application
