"""What an application keeps when its form is read again (applai.texts.form_reader): each answer
follows its field, the fill and its review are forgotten, planned again at the next answers gate."""

from collections import Counter
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from applai.models import NO_FIELD, Application, Label, forget_fill
from applai.text import fold
from applai.texts.draft.answer import COVER_LETTER
from applai.texts.draft.fields import drafted_fields
from applai.texts.draft.kept_texts import first_read, fits, in_fields


def _places(fields: list[dict[str, Any]]) -> dict[tuple[str, str, int], int]:
    """Each field's index by its folded label, its type and how many such fields come before."""
    seen, places = Counter[tuple[str, str]](), dict[tuple[str, str, int], int]()
    for index, field in enumerate(fields):
        same = fold(field["label"]) or field["label"], field["type"]  # a label with no Latin letter
        places[*same, seen[same]] = index
        seen[same] += 1
    return places


def carry_over(session: Session, application: Application, fields: list[dict[str, Any]]) -> None:
    """Before fields replace the application's form: move each answer, its text and decision
    kept, to the field of the same label and type, the letter to the form's letter slot; remove
    those whose field is gone, their labels kept, but one written by hand stays, in no field, as
    does one its field is now too short for; forget what follows the answers gate."""
    by_hand = first_read(session, application) if application.by_hand_until else None
    places, letter = _places(fields), drafted_fields(fields)[1]
    now_at = {old: places.get(key) for key, old in _places(application.form_fields or []).items()}
    variants = dict(application.answer_variants or {})
    for answer in session.scalars(in_fields(application.id)).all():
        is_letter = answer.kind == COVER_LETTER
        at = letter if is_letter else now_at.get(answer.field_index)
        kept = by_hand is not None and answer.created_at < by_hand
        free = at is not None and (is_letter or at != letter)  # the slot is the letter's alone
        if at is not None and free and not (kept and not fits(answer, fields[at])):
            answer.field_index, answer.label = at, fields[at]["label"]
            continue
        variants.pop(str(answer.id), None)  # SQLite may give its id to a new answer
        if kept:
            answer.field_index = NO_FIELD
        else:
            named = update(Label).where(Label.answer_id == answer.id)
            session.execute(named.values(answer_id=None))
            session.delete(answer)
    application.answer_variants = variants or None
    application.draft_error = application.rewrite_state = application.form_failed_page = None
    forget_fill(application)
