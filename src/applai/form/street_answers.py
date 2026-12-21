"""A required street field no source fills (the profile has no street) is asked in Review. The
answer is kept as a base answer: the form_filler enters it on « Remplir à nouveau » and on the
next form's street fields. A new answer replaces it."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.database import hold_write_lock
from applai.form.review.problems import merged_fields, street_asked
from applai.models import Application, StreetAnswer

MAX_STREET = 200


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                            max_length=MAX_STREET)]  # fmt: skip


class Refused(Exception):
    """A refused answer, with its status: 404 no application, 409 no street asked."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def answer(session: Session, user_id: int, application_id: int, value: str) -> None:
    """Keep the answer, under the write lock: a second answer replaces the first, never adds
    one. Raises Refused, writing nothing."""
    hold_write_lock(session)
    app = session.get(Application, application_id)
    if app is None or app.user_id != user_id:
        raise Refused(404, "no such application")
    fields = merged_fields(app.fields_to_fill, app.filled_fields, app.fill_plan)
    if not street_asked(app, fields):
        raise Refused(409, "No street is asked.")
    row = session.scalars(select(StreetAnswer).where(StreetAnswer.user_id == user_id)).first()
    if row is None:
        session.add(StreetAnswer(user_id=user_id, value=value))
    else:
        row.value = value


def kept(session: Session, user_id: int) -> str | None:
    """The street kept as a base answer, if any."""
    return session.scalars(
        select(StreetAnswer.value).where(StreetAnswer.user_id == user_id)
    ).first()
