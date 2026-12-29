"""A required choice the form_filler left blank (fill_choices) is asked in Review with its own
options. The answer, written in fill_choices, fills it on « Remplir à nouveau » and is kept as a
base answer, cited (ADR 0008), for a field with the same folded label. A new answer replaces."""

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.database import hold_write_lock
from applai.models import Application, ChoiceAnswer, StreetAnswer
from applai.orchestrator import FILL_AGAIN_STATES
from applai.profile import Profile
from applai.text import fold
from applai.texts.capture import MAX_FIELDS
from applai.texts.choice_picker import kept_answers
from applai.texts.draft.base import SALARY

CANDIDATE = "candidate"  # what a pick the candidate made in Review rests on (fill_choices)
# The base answers Review reads only when a field shows them (held).
WITHHELD = frozenset({SALARY, "street", "postal_code", "disability"})


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    options: list[str] = Field(max_length=MAX_FIELDS)


class Refused(Exception):
    """A refused answer, with its status: 404 no application, 409 not asked, 422 bad options."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def asked(app: Application, choice: dict[str, Any]) -> list[str] | None:
    """The options of the field a fill_choices entry is asked on in Review, else None."""
    index: int = choice["field"]
    field = app.fields_to_fill[index]
    blank_or_answered = choice["options"] is None or choice["rests_on"] == CANDIDATE
    if app.state in FILL_AGAIN_STATES and field.get("required") and blank_or_answered:
        return list(dict.fromkeys(field["options"]))  # one written twice, once
    return None


def answer(
    session: Session, user_id: int, application_id: int, field: int, options: list[str]
) -> None:
    """Write the answer to an asked field in fill_choices and as a base answer, under the write
    lock: a fill stored meanwhile is merged, not lost. Raises Refused, writing nothing."""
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
             "text": None, "pending": True}  # fmt: skip
    app.send_authorized_at = None  # the page still shows the old value (ADR 0003)
    app.fill_choices = [entry if i == at else c for i, c in enumerate(choices)]
    folded = fold(label)
    kept = kept_answers(session, user_id).get(folded, [])
    if not kept:
        session.add(ChoiceAnswer(user_id=user_id, label=label, folded=folded, options=options))
    for row in kept:
        row.label, row.options = label, options


def held(
    session: Session, user_id: int, profile: Profile, values: Sequence[str | list[str] | None]
) -> dict[str, Any]:
    """What Review reads of the base answers (applai.form.review_form, sent_check): the profile's,
    as Drafting is given them (applai.texts.draft.agent), so a text written from one is not
    unsupported. Those WITHHELD, and the street_answer kept from Review
    (applai.form.street_answers), go to the model only when one of values, the filled fields'
    or the pasted answers', is theirs, compared folded: the form_filler types them, an address
    the identity lacks among them, and a fill action records no source."""
    shown = {
        fold(v) for value in values for v in ([value] if isinstance(value, str) else value or [])
    }
    shown.discard("")
    answers = {
        name: answer.model_dump()
        for name, answer in profile.base_answers.items()
        if name not in WITHHELD or {fold(answer.fr), fold(answer.en)} & shown
    }
    found: dict[str, Any] = {"base_answers": answers} if answers else {}
    street = session.scalars(select(StreetAnswer.value).where(StreetAnswer.user_id == user_id))
    if (kept := street.first()) and fold(kept) in shown:
        found["street_answer"] = kept
    return found
