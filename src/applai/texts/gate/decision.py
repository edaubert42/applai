"""What every decision at the answers gate shares: a decision is a label at its level (ADR 0004).

The candidate accepts, edits or rejects an answer or a CV change, or clears a missing answer of an
optional field; each decision becomes a status and a label at the "answers" or the "cv" level.
Functions write in the caller's session and do not commit.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from applai.models import Application
from applai.texts.draft.answer import AnswerStatus
from applai.texts.draft.refusal import Refusal


class AnswerDecision(StrEnum):
    ACCEPT = "accept"
    EDIT = "edit"
    REJECT = "reject"
    CLEAR = "clear"  # leave a missing answer on an optional field blank


STATUS = {
    AnswerDecision.ACCEPT: AnswerStatus.ACCEPTED,
    AnswerDecision.EDIT: AnswerStatus.EDITED,
    AnswerDecision.REJECT: AnswerStatus.REJECTED,
    AnswerDecision.CLEAR: AnswerStatus.CLEARED,
}


class AnswerRequest(BaseModel):
    """A decision on an answer: an edit has its text, a reject its reason, a clear neither."""

    model_config = ConfigDict(extra="forbid")

    decision: AnswerDecision
    text: str | None = Field(default=None, max_length=20000)
    reason: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _what_each_decision_needs(self) -> "AnswerRequest":
        edits = self.decision == AnswerDecision.EDIT
        if edits != bool(self.text and self.text.strip()):
            raise ValueError("an edit, and only an edit, has a text")
        if self.decision == AnswerDecision.REJECT and not (self.reason and self.reason.strip()):
            raise ValueError("reject needs a reason")
        return self


class CitedFact(BaseModel):
    id: str
    text: str | None  # none: no longer in the profile, or a company fact no longer stored
    url: str | None = None  # a company fact's page


class NotFound(Exception):
    """No such application of the candidate, or no such answer of the application."""


class GateRefused(Refusal):
    """The application is not drafted, or an answer is not accepted nor edited yet."""


def owned_application(session: Session, user_id: int, application_id: int) -> Application:
    application = session.get(Application, application_id)
    if application is None or application.user_id != user_id:
        raise NotFound(application_id)
    return application
