"""What the candidate's tab reports to copilot after the fill (ADR 0014): each page's fields, the
values to keep for a retry, the send, confirmed or not, and « Je finis à la main ».

The candidate sends the form themselves, from any state (ADR 0024); record_sent only records it,
once: the state, its labels and what they changed as corrections. Review never holds the send back:
one sent before its result, or over a blocking problem, says so in its send's label (ADR 0016).

Each function writes in the caller's session, does not commit, and raises
applai.apply.copilot.Refused for an application that is not copilot's or not ready."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.apply.code_refill import drop_replaced
from applai.apply.copilot import Refused
from applai.apply.copilot_status import review_state
from applai.apply.copilot_take_over import DROPPED
from applai.database import hold_write_lock
from applai.form import validation
from applai.models import Application, DraftAnswer, Label
from applai.orchestrator import ENDED_STATES, SENT_STATES, Actor, ApplicationState, move
from applai.texts.correct import ANSWERS_LEVEL, word_diff
from applai.texts.draft.answer import AnswerStatus
from applai.texts.draft.kept_texts import in_fields

# What the send's label says when it went out before Review's result, or over a blocking problem.
REVIEW_RUNNING, REVIEW_BLOCKING = "review_running", "review_blocking"
NOT_COPILOT = "refused_not_copilot"  # a code the extension words


def _copilot_app(session: Session, user_id: int, application_id: int) -> Application:
    """The copilot application, read under the write lock: of two reports at once, the second
    reads what the first kept."""
    hold_write_lock(session)
    app = session.get(Application, application_id)
    if app is None or app.user_id != user_id:
        raise Refused(404, "no such application")
    if app.copilot_at is None:
        raise Refused(409, NOT_COPILOT)
    return app


def _send_target(session: Session, user_id: int, application_id: int) -> Application | None:
    """The copilot application the candidate sends, whatever its state (ADR 0024), or None when
    already sent (idempotent)."""
    app = _copilot_app(session, user_id, application_id)
    if app.state == ApplicationState.DROPPED:
        raise Refused(409, DROPPED)
    return None if app.state in SENT_STATES else app


def _ready(app: Application) -> bool:
    """Whether the form was filled, or left to the candidate by hand."""
    by_hand = app.state == ApplicationState.ANSWERS_CHECKED and app.copilot_by_hand_at is not None
    return app.state == ApplicationState.FILLED or by_hand


def _merge_fields(
    stored: list[dict[str, Any]] | None, page: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Keep each page's read; a read with the same set of labels replaces that page in place, never
    the entry made for a text no page saved yet (applai.apply.code_refill)."""
    pages, labels, entry = list(stored or []), {f["label"] for f in page}, {"fields": page}
    for index, existing in enumerate(pages):
        if not existing.get("unsaved") and {f["label"] for f in existing["fields"]} == labels:
            pages[index] = entry
            return pages
    return [*pages, entry]


def _answer_field(app: Application, answer: DraftAnswer) -> int | None:
    form, to_fill = app.form_fields or [], app.fields_to_fill
    if len(to_fill) == len(form):
        return answer.field_index if answer.field_index < len(to_fill) else None
    nth = sum(f["label"] == answer.label for f in form[: answer.field_index])
    matches = [i for i, f in enumerate(to_fill) if f["label"] == answer.label]
    return matches[nth] if nth < len(matches) else None


def save_fields(
    session: Session, user_id: int, application_id: int, fields: list[dict[str, Any]]
) -> None:
    """Store one page's fields read before « Suivant » or send on an active copilot application."""
    app = _copilot_app(session, user_id, application_id)
    if app.state in ENDED_STATES:
        raise Refused(409, f"Application {application_id} is already {app.state}.")
    app.copilot_fields = _merge_fields(app.copilot_fields, fields)


def save_edits(
    session: Session, user_id: int, application_id: int, fields: list[dict[str, Any]]
) -> None:
    """Keep the form's own fields saved from the candidate's tab, for « Réessayer »
    (applai.form.filling.with_saved), but a text an adjusted answer replaced (drop_replaced).
    Never read as corrections: only the send reads those."""
    if (app := _send_target(session, user_id, application_id)) is None:
        return
    if not _ready(app):
        raise Refused(409, f"Application {application_id} is not filled yet.")
    labels = {f["label"] for f in app.fields_to_fill}
    page = [f for f in fields if f["label"] in labels]
    if page:
        drop_replaced(app, page)
        app.copilot_saved = _merge_fields(app.copilot_saved, page)


def _review_note(application: Application) -> str | None:
    """What the trace says of Review at a send click: still running, or a blocking problem."""
    if review_state(application) == "running":
        return REVIEW_RUNNING
    blocking = any(p["severity"] == "blocking" for p in application.review_problems or [])
    return REVIEW_BLOCKING if blocking else None


def record_sent(
    session: Session, user_id: int, application_id: int,
    posted: Any = None, *, read_error: bool = False,
) -> bool:  # fmt: skip
    """Record a candidate's copilot send, corrections and autonomy labels; idempotent if sent.
    Sent before its form was filled, there is nothing to compare: the answers nobody accepted
    get no label, nor the application's form (ADR 0024)."""
    if (app := _send_target(session, user_id, application_id)) is None:
        return False
    if not read_error and (fields := validation.shown_fields(posted)) is not None:
        app.copilot_fields, app.send_read_error = _merge_fields(app.copilot_fields, fields), None
    unread = read_error or app.send_read_error is not None  # this read, or an earlier click's
    # Review never holds the send back (ADR 0016): the trace says it, as of the first click.
    noted = [n for n in (app.copilot_send_note or _review_note(app),) if n]
    app.copilot_send_unconfirmed_at = app.send_authorized_at = app.send_error = None
    app.copilot_send_note, ready = None, _ready(app)
    move(session, app, ApplicationState.SENT, Actor.CANDIDATE)
    pages = app.copilot_fields
    shown = None if pages is None or unread else [f for p in pages for f in p["fields"]]
    compared = validation.record_send_corrections(session, app, shown, kept=True) if ready else None

    def add(level: str, decision: str, correction: bool = False, reasons: list[str] | None = None,
            **more: Any) -> None:  # fmt: skip
        session.add(Label(user_id=user_id, offer_id=app.offer_id, application_id=app.id,
                          level=level, decision=decision, reasons=reasons or [],
                          correction=correction, **more))  # fmt: skip

    add(validation.APPLICATION_LEVEL, "sent", reasons=noted)
    if compared is not None:
        by_field = {at: (filled, sent) for at, _, filled, sent in compared}
        gated = select(Label.answer_id).where(Label.decision.in_(("accepted", "edited")))
        labeled = set(session.scalars(gated.where(Label.application_id == app.id)))
        query = in_fields(app.id)
        for answer in session.scalars(query.order_by(DraftAnswer.field_index, DraftAnswer.id)):
            if (at := _answer_field(app, answer)) is not None and at in by_field:
                filled, sent = by_field[at]
                changed = sent != filled
                diff = word_diff(filled, sent or "") if changed else None
                decision = AnswerStatus.EDITED if changed else AnswerStatus.ACCEPTED
                if changed or answer.id not in labeled:  # accepted at the gate: counted there
                    add(ANSWERS_LEVEL, decision, changed, diff=diff, answer_id=answer.id)
        corrected = any(s != f for _, _, f, s in compared) or app.copilot_by_hand_at is not None
        add(validation.APPLICATION_LEVEL, "validated", corrected)
    session.flush()
    return True


def mark_unconfirmed(
    session: Session, user_id: int, application_id: int, now: datetime,
    posted: Any = None, *, read_error: bool = False,
) -> None:  # fmt: skip
    """Note that the candidate clicked send without seeing a confirmation; keeps state. A failed
    read keeps the pages read so far but marks them incomplete (send_read_error) until a later
    send click reads the last page."""
    if (app := _send_target(session, user_id, application_id)) is None:
        return
    if read_error:
        app.send_read_error = validation.SEND_NOT_READ
    elif (fields := validation.shown_fields(posted)) is not None:
        app.copilot_fields, app.send_read_error = _merge_fields(app.copilot_fields, fields), None
    app.copilot_send_unconfirmed_at = now
    app.copilot_send_note = app.copilot_send_note or _review_note(app)


def finish_by_hand(session: Session, user_id: int, application_id: int, now: datetime) -> None:
    """Allow the candidate to finish a copilot application whose fill failed in their tab."""
    app = _copilot_app(session, user_id, application_id)
    if app.state != ApplicationState.ANSWERS_CHECKED or app.fill_error is None:
        raise Refused(409, f"Application {application_id} has no failed fill to finish by hand.")
    app.copilot_by_hand_at = app.copilot_by_hand_at or now
