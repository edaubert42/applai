"""The candidate's answers to required choices (« Relecture »): a required choice field the
form_filler left blank (fill_choices) is asked in Review with its own options, while the form
may be filled again. The answer, written with this application's fill_choices entry in one
transaction, fills that field on « Remplir à nouveau » (applai.form.form_filler), and is kept
as a base answer: the form_filler gets it for any field asking the same question, the same
folded label, with the profile's base answers, and cites it (ADR 0008). profile.yaml stays
read only; answering the same question again replaces the answer kept.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.database import hold_write_lock
from applai.models import Application, ChoiceAnswer
from applai.text import fold
from applai.texts.capture import MAX_FIELDS

CANDIDATE = "candidate"  # what a pick the candidate made in Review rests on (fill_choices)


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    options: list[str] = Field(max_length=MAX_FIELDS)


class Refused(Exception):
    """An answer refused, with its HTTP status: 404 no such application, 409 a field not asked,
    422 an answer off the field's own options (one unless a checkbox)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def asked(app: Application, choice: dict[str, Any]) -> list[str] | None:
    """The options of the field a fill_choices entry is asked on, in Review: a required choice
    left blank or answered by the candidate, while the form may be filled again; else None."""
    from applai.form.browser import FILL_AGAIN_STATES  # imported here: it imports Review

    index: int = choice["field"]
    field = app.fields_to_fill[index]
    blank_or_answered = choice["options"] is None or choice["rests_on"] == CANDIDATE
    if app.state in FILL_AGAIN_STATES and field.get("required") and blank_or_answered:
        return list(field["options"])
    return None


def answer(
    session: Session, user_id: int, application_id: int, field: int, options: list[str]
) -> None:
    """Write the candidate's answer to an asked field in this application's fill_choices and as
    a base answer, under the write lock: a fill stored meanwhile is merged, not lost. Raises
    Refused, and writes nothing then."""
    hold_write_lock(session)
    app = session.get(Application, application_id)
    if app is None or app.user_id != user_id:
        raise Refused(404, "no such application")
    choices = app.fill_choices or []
    at = next((i for i, c in enumerate(choices) if c["field"] == field), None)
    if at is None or asked(app, choices[at]) is None:
        raise Refused(409, f"Field {field} is not asked.")
    asked_on: dict[str, Any] = app.fields_to_fill[field]
    most = len(asked_on["options"]) if asked_on["type"] == "checkbox" else 1
    unique = len(set(options)) == len(options)
    if not 0 < len(options) <= most or not unique or not set(options) <= set(asked_on["options"]):
        raise Refused(422, f"The answer is not one of field {field}'s options.")
    label = asked_on["label"]
    entry = {"field": field, "label": label, "options": options, "rests_on": CANDIDATE,
             "text": None}  # fmt: skip
    app.fill_choices = [entry if i == at else c for i, c in enumerate(choices)]
    folded = fold(label)
    kept = session.scalars(
        select(ChoiceAnswer).where(ChoiceAnswer.user_id == user_id, ChoiceAnswer.folded == folded)
    ).first()
    if kept is None:
        session.add(ChoiceAnswer(user_id=user_id, label=label, folded=folded, options=options))
    else:
        kept.label, kept.options = label, options


def base_answers(session: Session, user_id: int, labels: list[str]) -> dict[str, list[str]]:
    """The candidate's answers kept for these fields' questions, by their label as answered."""
    folded = {fold(label) for label in labels}
    kept = session.scalars(
        select(ChoiceAnswer).where(ChoiceAnswer.user_id == user_id, ChoiceAnswer.folded.in_(folded))
    )
    return {answer.label: answer.options for answer in kept}
