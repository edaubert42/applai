"""The form gate and final validation (« Validation finale »): labels and state moves.

After Review checks a filled form, the candidate checks the form in Chrome (recording any
fields corrected by hand as a correction at the form level, ADR 0004); the gate refuses a
blocking problem of the review unless the note says why it is wrong, and an empty required
field always (fill again, then a new review, clears it). The candidate then validates the full
application and authorizes its send, the three in one click (validate_and_authorize), and may
mark it sent once submitted by hand (ADR 0003) — or marks a non-terminal application sent
outside applAI, a send the candidate already made without it, or drops it,
saying why with the offer's decline reasons or offer_closed. A drop is a correction at the
full-application level unless the offer closing is its only reason, which says nothing about
the answers or the form, or until the candidate rescues the application (rescue_application).
The extension sends a validated application whose send is authorized (to_send): its send
(record_extension_send) moves it to sent with the fields the tab showed (FieldShown); its
failure (record_send_failure) clears the authorization, never retried blindly.
Functions write in the caller's session and do not commit, except write_sent_in_background,
which reads the sent application in its own session and writes it to Notion.
"""

from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.form.review.problems import (
    CV_MISSING,
    CV_OTHER_DAY,
    GENDER,
    LETTER_MISSING,
    NOT_TAILORED,
    REQUIRED_EMPTY,
    SITE_ENTRY,
    UNFILLED,
    holds,
    merged_fields,
)
from applai.models import (
    BLOCKED,
    Application,
    Label,
    Offer,
    SendCorrection,
    StateChange,
    Supervision,
)
from applai.offers.review import Reason
from applai.orchestrator import Actor, ApplicationState, TransitionError, move
from applai.texts.capture import MAX_FIELDS, MAX_LABEL, MAX_TEXT
from applai.texts.draft.fields import last_page
from applai.watch import notion
from applai.watch.page.logos import LOGOS_DIR, cached_logo

OFFER_CLOSED = "offer_closed"  # the site took the offer down
OUTSIDE_APPLAI = "outside_applai"  # the candidate sent it without applAI
SEND_NOT_READ = "send_not_read"  # the tab was not read before the send, or its read had no field

FORM_LEVEL, APPLICATION_LEVEL = "form", "application"
type _FieldLabel = Annotated[str, Field(min_length=1, max_length=MAX_LABEL)]
_Text = Annotated[str, Field(max_length=MAX_TEXT)]

# Why the extension could not send: the application shows send_<reason>.
type SendReason = Literal["no_tab", "captcha", "no_button", "not_confirmed", "not_sent"]


class FieldShown(BaseModel):
    """One field as the tab showed it just before the send (extension/forms.js readForm)."""

    model_config = ConfigDict(extra="forbid")
    label: str = Field(max_length=MAX_LABEL)
    value: _Text | list[_Text] | None = None
    file: str | None = Field(None, max_length=MAX_LABEL)


_SHOWN = TypeAdapter(Annotated[list[FieldShown], Field(max_length=MAX_FIELDS)])


def shown_fields(raw: Any) -> list[dict[str, Any]] | None:
    """The fields the tab showed, as posted; None when they cannot be kept: not read."""
    if raw is not None:
        with suppress(ValidationError):
            return [field.model_dump() for field in _SHOWN.validate_python(raw)]
    return None


class NotFound(Exception):
    """No application with this id belongs to the candidate."""


class FormCheckedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    corrected_fields: list[_FieldLabel] = Field(
        default_factory=list[_FieldLabel], max_length=MAX_FIELDS
    )
    note: str | None = Field(default=None, max_length=2000)


class Refused(Exception):
    """« Tout est bon, envoyer » refused, its code shown as message.<code> on the screen; or
    the extension's send, of an application not waiting for it (send_not_authorized)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ValidateAndAuthorizeRequest(FormCheckedRequest):
    """The state the screen shows, refused as stale when the application left it, and the form
    check recorded when that state is reviewed."""

    state: Literal["reviewed", "form_checked", "validated"]

    @model_validator(mode="after")
    def _fields_only_when_reviewed(self) -> Self:
        if self.state != ApplicationState.REVIEWED and (self.corrected_fields or self.note):
            raise ValueError("the form is already checked: no corrected fields nor note")
        return self


class DropRequest(BaseModel):
    """Why the candidate drops an application: at least one reason, and a note.

    already_applied is not one: mark_sent_outside records that case."""

    model_config = ConfigDict(extra="forbid")
    reasons: list[Reason | Literal["offer_closed"]] = Field(
        min_length=1, max_length=len(Reason) + 1
    )
    note: str | None = Field(default=None, max_length=2000)

    @field_validator("reasons")
    @classmethod
    def _not_already_applied(cls, reasons: list[str]) -> list[str]:
        if Reason.ALREADY_APPLIED in reasons:
            raise ValueError("already_applied is not a drop: record the send outside applAI")
        return reasons


def _record(
    session: Session, user_id: int, application_id: int, to_state: ApplicationState,
    level: str, decision: str, reasons: list[str] | None = None,
    note: str | None = None, correction: bool = False, only_from: str | None = None,
    actor: Actor = Actor.CANDIDATE,
) -> Label:  # fmt: skip
    app = session.get(Application, application_id)
    if app is None or app.user_id != user_id:
        raise NotFound(application_id)
    if only_from is not None and app.state != only_from:
        why = f"this gate moves it only from {only_from}"
        raise TransitionError(app, app.state, to_state, actor, why)
    if to_state in (ApplicationState.SENT, ApplicationState.DROPPED):
        app.send_authorized_at, app.send_error = None, None
    move(session, app, to_state, actor)
    label = Label(
        user_id=user_id, offer_id=app.offer_id, application_id=app.id, level=level,
        decision=decision, reasons=list(reasons or []), note=note, correction=correction,
    )  # fmt: skip
    session.add(label)
    session.flush()
    return label


# Why the form gate refuses, by code: the screen shows message.<code> in the candidate's language.
_FORM_REFUSALS = {
    "validation_review_pending": "its review has not arrived",
    "validation_required_empty": (
        "its review found a required field, the CV or the cover letter empty, or a field left"
        " unfilled: fill the form again"
    ),
    "validation_fill_again": (
        "its review found an untailored CV, another's CV or a gender marker: fill the form again"
    ),
    "validation_blocking": (
        "its review found a blocking problem: fill the form again, or say in the note why"
    ),
}


def _form_refused(app: Application, note: str | None) -> str | None:
    """Why the form gate refuses, as a code of _FORM_REFUSALS: its review is not in, or found a
    blocking problem. A note saying why lets a model's blocking problem through, never a code
    problem (empty required field, CV or letter, unfilled field, an entry the site left in error,
    untailored CV, another application's CV, gender marker): fill again."""
    if app.review_problems is None:
        return "validation_review_pending"  # a form filled again waits for the new one
    blocking = {p["message"] for p in app.review_problems if p["severity"] == "blocking"}
    if blocking & {REQUIRED_EMPTY, LETTER_MISSING, CV_MISSING, UNFILLED, SITE_ENTRY}:
        return "validation_required_empty"
    if blocking & {NOT_TAILORED, GENDER, CV_OTHER_DAY}:
        return "validation_fill_again"
    if blocking and not (note or "").strip():
        return "validation_blocking"
    return None


def check_form(
    session: Session, user_id: int, application_id: int, request: FormCheckedRequest
) -> Label:
    """Record the form check label and move reviewed -> form_checked, once its review is in
    and holds no blocking problem the note does not answer (_form_refused)."""
    app = session.get(Application, application_id)
    if app is not None and app.user_id == user_id and (code := _form_refused(app, request.note)):
        why = _FORM_REFUSALS[code]
        raise TransitionError(app, app.state, ApplicationState.FORM_CHECKED, Actor.CANDIDATE, why)
    fields = request.corrected_fields
    return _record(
        session, user_id, application_id, ApplicationState.FORM_CHECKED, FORM_LEVEL,
        "edited" if fields else "accepted", reasons=fields, note=request.note,
        correction=bool(fields),
    )  # fmt: skip


def validate_application(session: Session, user_id: int, application_id: int) -> Label:
    """Record final validation and move form_checked -> validated."""
    return _record(
        session, user_id, application_id, ApplicationState.VALIDATED, APPLICATION_LEVEL, "validated"
    )


def validate_and_authorize(
    session: Session, user_id: int, application_id: int,
    request: ValidateAndAuthorizeRequest, now: datetime,
) -> None:  # fmt: skip
    """« Tout est bon, envoyer »: record the steps still missing among the form check,
    final validation and the send authorization (ADR 0003), from the state the screen shows.

    Raises Refused, and writes nothing once the caller rolls back, when the state is no longer
    the screen's, the form is being filled again, the send is already authorized, or the form
    gate refuses (_form_refused)."""
    app = session.get(Application, application_id)
    if app is None or app.user_id != user_id:
        raise NotFound(application_id)
    if app.state != request.state:
        raise Refused("validation_stale")
    if app.fill_again_at is not None:  # authorized on the new tab, once it is filled
        raise Refused("validation_filling_again")
    if app.send_authorized_at is not None:
        raise Refused("validation_authorized")
    if any(c.get("pending") for c in app.fill_choices or []):
        raise Refused("validation_required_empty")  # an answer the page has not got: fill again
    if app.state == ApplicationState.REVIEWED and (code := _form_refused(app, request.note)):
        raise Refused(code)
    try:
        if app.state == ApplicationState.REVIEWED:
            check_form(session, user_id, application_id, request)
        if app.state == ApplicationState.FORM_CHECKED:
            validate_application(session, user_id, application_id)
    except TransitionError:  # another request moved it since it was read
        raise Refused("validation_stale") from None
    app.send_authorized_at, app.send_error = now, None


def mark_sent(session: Session, user_id: int, application_id: int) -> Label:
    """Record manual send and move validated -> sent."""
    return _record(
        session, user_id, application_id, ApplicationState.SENT, APPLICATION_LEVEL, "sent",
        only_from=ApplicationState.VALIDATED,
    )  # fmt: skip


def _last_page_labels(app: Application) -> list[str]:
    """The labels of the required fields of the form's last page, or of the whole form read at
    once, checkboxes apart. The filler may have met later pages than those read (unread_fields)."""
    met = [field for field in app.unread_fields or [] if "error" not in field]
    fields = [*(app.form_fields or []), *met]
    last = [field for field in fields if field.get("page") == last_page(fields)]
    return [f["label"] for f in last if f["required"] and f["type"] != "checkbox"]


class SendToDo(BaseModel):
    """A form the extension is to send: its tab is the last fill's, the form checked."""

    application_id: int
    url: str
    tab_id: int | None  # the only tab to send it in; none: that tab closed
    labels: list[str]  # the tab shows them all, or is not sent, at another address than url


def to_send(session: Session, user_id: int) -> list[SendToDo]:
    """Each validated application with an active send authorization and a form URL (ADR 0003)."""
    rows = session.scalars(
        select(Application)
        .where(
            Application.user_id == user_id,
            Application.state == ApplicationState.VALIDATED,
            Application.send_authorized_at.is_not(None),
            Application.form_url.is_not(None),
        )
        .order_by(Application.id)
    )
    return [
        SendToDo(
            application_id=app.id,
            url=app.form_url,
            tab_id=app.send_tab,
            labels=_last_page_labels(app),
        )
        for app in rows
        if app.form_url
    ]


def _waiting_send(session: Session, user_id: int, application_id: int) -> Application:
    app = session.get(Application, application_id)
    if app is None or app.user_id != user_id:
        raise NotFound(application_id)
    if app.state != ApplicationState.VALIDATED or app.send_authorized_at is None:
        raise Refused("send_not_authorized")
    return app


def record_extension_send(session: Session, user_id: int, application_id: int, posted: Any) -> None:
    """Record a form the extension submitted and saw confirmed: validated -> sent, with what
    the candidate changed in the tab before (record_send_corrections, posted as FieldShown).
    Raises NotFound, and Refused, recording nothing, unless it waits for that send."""
    app = _waiting_send(session, user_id, application_id)
    mark_sent(session, user_id, application_id)
    record_send_corrections(session, app, posted)


def record_send_failure(
    session: Session, user_id: int, application_id: int, reason: SendReason, now: datetime
) -> None:
    """Record why the extension could not send, keeping the state, and clear its send
    authorization so it is never retried blindly. The supervisor's mark is written here: a
    later ask forgets the error, maybe before its tick. Raises as record_extension_send."""
    app = _waiting_send(session, user_id, application_id)
    error = f"send_{reason}"
    app.send_authorized_at, app.send_error = None, error
    mark = Supervision(user_id=user_id, application_id=application_id, stage="send")
    mark.action, mark.error, mark.step = BLOCKED, error, "send_by_hand"
    mark.at = now
    session.add(mark)


def write_sent_in_background(
    database: Engine, data_dir: Path, application_id: int, *, base_url: str | None = None
) -> None:
    """Write a sent application to Notion in the background, with the status of where it stands
    now: an interview may be recorded before the send is. Never raises or rolls back."""
    with notion.row_lock:
        _write_sent(database, data_dir, application_id, base_url)


def _write_sent(
    database: Engine, data_dir: Path, application_id: int, base_url: str | None
) -> None:
    try:
        with Session(database) as session:
            app = session.get(Application, application_id)
            offer = session.get(Offer, app.offer_id) if app else None
            if app is None or offer is None:
                return
            sent_at = session.scalar(
                select(StateChange.changed_at)
                .where(StateChange.application_id == application_id, StateChange.to_state == "sent")
                .order_by(StateChange.id.desc())
                .limit(1)
            )
            title, company, url = offer.title, offer.company, offer.url
            logo = offer.logo or cached_logo(company, Path(data_dir) / LOGOS_DIR)
            fields = merged_fields(app.fields_to_fill, app.filled_fields, app.fill_plan)
            letter = any("cover_letter" in f.slots and holds(f, "cover_letter") for f in fields)
            stands = notion.standing(app)
        sent_on = (
            sent_at.replace(tzinfo=UTC).astimezone().date()
            if sent_at is not None
            else datetime.now().astimezone().date()
        )
        wrote = notion.write_sent(
            data_dir, title, company, url, sent_on=sent_on, logo=logo, base_url=base_url,
            cover_letter=letter, stands=stands,
        )  # fmt: skip
    except Exception as err:
        notion.write_failed(data_dir, err)
        return
    if wrote:
        notion.set_write_status(data_dir, ok=True)


def _text(value: str | list[str] | None) -> str:
    return ", ".join(value) if isinstance(value, list) else value or ""


def record_send_corrections(
    session: Session, app: Application, posted: Any, *, kept: bool = False
) -> list[tuple[int, str, str, str | None]] | None:
    """Record what the candidate changed in the tab before the extension sent it: each field
    filled with a value (filled_fields), the n-th of its label in the form, against the n-th
    the tab showed with it (posted, as FieldShown), a file input by its file name; a difference
    is a SendCorrection, a field not found one with no value sent. A tab not read (posted None,
    fields that cannot be kept, shown_fields, or no field at all where some were filled, #1416):
    send_read_error, and None.
    kept: posted is that list already (joined pages), not capped again."""
    shown = posted if kept else shown_fields(posted)
    by_label: dict[str, list[dict[str, Any]]] = {}
    for seen in shown or []:
        by_label.setdefault(seen["label"], []).append(seen)
    fields = app.fields_to_fill
    compared: list[tuple[int, str, str, str | None]] = []
    for entry in app.filled_fields or []:
        at: int = entry["field"]
        if at >= len(fields):
            continue
        label, key = fields[at]["label"], "file" if fields[at]["type"] == "file" else "value"
        found = by_label.get(label, [])[sum(f["label"] == label for f in fields[:at]) :]
        filled, sent = _text(entry.get(key)), _text(found[0].get(key)) if found else None
        if filled:  # an empty field, or one left unfilled, is not filled
            compared.append((at, label, filled, sent))
    if shown is None or (compared and not shown):
        app.send_read_error = SEND_NOT_READ
        return None
    ids = {"user_id": app.user_id, "application_id": app.id}
    for _, label, filled, sent in compared:
        if sent != filled:
            session.add(SendCorrection(**ids, label=label, filled=filled, sent=sent))
    return compared


def mark_sent_outside(session: Session, user_id: int, application_id: int) -> Label:
    """Record a send the candidate made outside applAI and move any non-terminal state -> sent.

    It only records: nothing is sent, and a send authorization is cleared (ADR 0003). Not from
    refused: refused -> sent is the undo of a refusal, the application was sent already.
    """
    app = session.get(Application, application_id)
    if app is not None and app.state == ApplicationState.REFUSED:
        why = "it was sent already"
        raise TransitionError(app, app.state, ApplicationState.SENT, Actor.CANDIDATE, why)
    return _record(
        session, user_id, application_id, ApplicationState.SENT, APPLICATION_LEVEL, "sent",
        reasons=[OUTSIDE_APPLAI],
    )  # fmt: skip


def drop_application(
    session: Session, user_id: int, application_id: int, request: DropRequest
) -> Label:
    """Drop any non-terminal application and record the label with its reasons."""
    reasons = [str(reason) for reason in request.reasons]
    return _record(
        session, user_id, application_id, ApplicationState.DROPPED, APPLICATION_LEVEL,
        "dropped", reasons=reasons, note=request.note,
        correction=any(reason != OFFER_CLOSED for reason in reasons),
    )  # fmt: skip


def rescue_application(session: Session, user_id: int, application_id: int) -> StateChange:
    """« Repêcher »: move a dropped application back to the state it left at its last drop.

    Its drop label stays, no longer a correction: the candidate took the drop back. Fast apply
    given before the drop ends, so the application passes every gate by the candidate's hand
    (ADR 0003, 0012); its send authorization ended with the drop. Raises NotFound, and
    TransitionError when it is not dropped or another session rescued it first."""
    app = session.get(Application, application_id)
    if app is None or app.user_id != user_id:
        raise NotFound(application_id)
    before = session.scalar(  # the state its last drop left
        select(StateChange.from_state)
        .where(
            StateChange.application_id == app.id,
            StateChange.to_state == ApplicationState.DROPPED,
        )
        .order_by(StateChange.id.desc())
        .limit(1)
    )
    if app.state != ApplicationState.DROPPED or before is None:
        raise TransitionError(app, app.state, "its stage before a drop", Actor.CANDIDATE,
                              "only a dropped application is rescued")  # fmt: skip
    change = move(session, app, before, Actor.CANDIDATE, rescue=True)
    app.fast_apply_at = app.fast_apply_stopped = None
    drop = session.scalar(
        select(Label)
        .where(Label.application_id == app.id, Label.level == APPLICATION_LEVEL,
               Label.decision == ApplicationState.DROPPED)
        .order_by(Label.id.desc())
        .limit(1)
    )  # fmt: skip
    if drop is not None:  # none for an application dropped before labels were recorded
        drop.correction = False
    return change


def drop_closed_offer(session: Session, user_id: int, application_id: int) -> Label:
    """The supervisor drops an application below validated whose offer the site closed, with
    the label drop_application records for offer_closed alone: no correction."""
    return _record(
        session, user_id, application_id, ApplicationState.DROPPED, APPLICATION_LEVEL,
        "dropped", reasons=[OFFER_CLOSED], actor=Actor.SUPERVISOR,
    )  # fmt: skip
