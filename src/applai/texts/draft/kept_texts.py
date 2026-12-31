"""The texts of an application that was by hand, once the candidate resumed it
(applai.apply.by_hand.hand_over): kept word for word, in no field (NO_FIELD) until its form is read.

place() gives them their fields as Drafting begins, on the form or on a later page, whoever read
it; Drafting then writes the others alone. The letter takes the letter's slot
(applai.texts.draft.fields), on each page that has one; an answer, the text box Drafting would
answer with the same label, when it is the only field and the only answer with it. A text longer
than its field's max_chars, or that the candidate rejected, is put in no field, never cut: it stays
stored, and Drafting writes that field."""

from collections import Counter
from datetime import datetime
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from applai.models import NO_FIELD, Application, DraftAnswer, StateChange
from applai.orchestrator import ApplicationState
from applai.text import fold
from applai.texts.draft.answer import COVER_LETTER, QUESTION, AnswerStatus
from applai.texts.draft.checks import DraftingError
from applai.texts.draft.fields import drafted_fields


def place(session: Session, application: Application, page: range | None) -> None:
    """Give the kept texts the fields of the application's form that take them, those of page
    alone when given, in the caller's transaction, under Drafting's lock on the application."""
    if application.by_hand_until is None:
        return
    query = select(DraftAnswer).where(DraftAnswer.application_id == application.id)
    texts = list(session.scalars(query.order_by(DraftAnswer.id)))
    fields, taken = application.form_fields or [], {text.field_index for text in texts}
    placed = any(t.kind == COVER_LETTER and t.field_index != NO_FIELD for t in texts)
    questions, slot = drafted_fields(fields, page, placed)
    free = [i for i in (*questions, slot) if i is not None and i not in taken]
    letter = _letter(session, application, texts)
    if letter is not None and slot is not None and slot in free and fits(letter, fields[slot]):
        letter = letter if letter.field_index == NO_FIELD else _again(letter)
        letter.field_index, letter.label = slot, fields[slot]["label"]
        session.add(letter)
        free.remove(slot)
    kept = [t for t in texts if t.field_index == NO_FIELD and t.kind == QUESTION and _usable(t)]
    boxes = {_words(fields[i]["label"]): i for i in free if fields[i]["type"] in _TYPED}
    same = Counter(_words(field["label"]) for field in fields)
    alike = Counter(_words(answer.label) for answer in kept)
    for answer in kept:
        words = _words(answer.label)
        at = boxes.get(words)
        if at is not None and same[words] == alike[words] == 1 and fits(answer, fields[at]):
            answer.field_index, answer.label = at, fields[at]["label"]


def first_read(session: Session, application: Application) -> datetime | None:
    """When the form was first read: a resumed application's older texts were written by hand."""
    read = select(func.min(StateChange.changed_at)).where(
        StateChange.application_id == application.id,
        StateChange.to_state == ApplicationState.FORM_CAPTURED,
    )
    return session.scalar(read)


def in_fields(application_id: int) -> Select[DraftAnswer]:
    """The application's answers that a field of its form takes: all but the texts kept in none."""
    of_it = select(DraftAnswer).where(DraftAnswer.application_id == application_id)
    return of_it.where(DraftAnswer.field_index != NO_FIELD)


def field_of(answer: DraftAnswer) -> int:
    """The index of the field the answer fills. Raises DraftingError when it is in none."""
    if answer.field_index == NO_FIELD:
        raise DraftingError(f"Answer {answer.id} is in no field of the form.")
    return answer.field_index


_TYPED = ("text", "textarea")


def _letter(
    session: Session, application: Application, texts: list[DraftAnswer]
) -> DraftAnswer | None:
    """The letter written by hand, in no field yet or in an earlier page's slot: the one older
    than the first read of the form."""
    first = first_read(session, application)
    letters = (t for t in texts if t.kind == COVER_LETTER and _usable(t))
    return next((t for t in letters if first is None or t.created_at < first), None)


def _again(letter: DraftAnswer) -> DraftAnswer:
    """The letter, as the candidate last read it, for another page's slot."""
    return DraftAnswer(
        user_id=letter.user_id,
        application_id=letter.application_id,
        agent_run_id=letter.agent_run_id,
        kind=COVER_LETTER,
        sentences=letter.sentences,
        text=letter.edited_text or letter.text,
        formal=letter.formal,
        judge_issues=letter.judge_issues,
    )


def _words(label: str) -> str:
    return fold(label) or label  # a label with no Latin letter


def _usable(text: DraftAnswer) -> bool:
    return bool(text.edited_text or text.text) and text.status != AnswerStatus.REJECTED


def fits(text: DraftAnswer, field: dict[str, Any]) -> bool:
    """Whether the text, as the candidate last read it, is within its field's max_chars."""
    limit = field.get("max_chars")
    return not limit or len(text.edited_text or text.text) <= limit
