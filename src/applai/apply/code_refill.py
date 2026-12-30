"""A text adjusted on copilot past drafted (applai.texts.adjust) is handed to the page code fills
(applai.apply.code_fill): the loop's next post sends it again.

refill does it, in the transaction that replaces the text. PageRefill is what a rewrite and a
picked variant take: a letter its field takes as a file is rendered again first, as the fill plan
renders it (applai.form.filling.rendered_letter), with no session and no write lock held
(Chromium takes seconds); its cover_letter.pdf is then replaced as the text is stored, and put
back if that transaction fails, so the file is always the stored letter's. A letter over one
page, a render or a write that fails is FileNotReady: the text and its PDF stay.
"""

import os
from copy import deepcopy
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session
from starlette.datastructures import State

from applai.database import hold_write_lock
from applai.form.fill_files import LETTER_PDF
from applai.form.fill_queue import NEW_FILE, SAVED, page_keys
from applai.form.filling import FillingError, rendered_letter
from applai.models import Application, DraftAnswer, Offer
from applai.orchestrator import ENDED_STATES, ApplicationState
from applai.profile import Profile
from applai.texts.adjust import FileNotReady
from applai.texts.draft.answer import COVER_LETTER, AnswerStatus
from applai.texts.draft.checks import DraftingError

# Where the page is handed nothing: the plan to come reads the text.
EARLY = (ApplicationState.CREATED, ApplicationState.FORM_CAPTURED, ApplicationState.DRAFTED)


class PageRefill:
    """refill for one request, the PDF of each letter attached as a file made ready before."""

    def __init__(self, state: State, profile: Profile) -> None:
        self.state, self.profile = state, profile
        self.letters: dict[int, tuple[str, bytes]] = {}  # by answer: the text rendered, its PDF

    def ready(self, answer_id: int, text: str) -> None:
        """Render the answer's new text when the page takes it as a file. Raises FileNotReady."""
        with Session(self.state.engine) as session:
            answer = session.get_one(DraftAnswer, answer_id)
            app = session.get_one(Application, answer.application_id)
            field = (app.form_fields or [])[answer.field_index]
            open_page = app.by_hand_at is None and app.state not in (*EARLY, *ENDED_STATES)
            if not (open_page and _takes_file(answer, field)):
                return
            o, language = session.get_one(Offer, app.offer_id), app.copilot_language
            offer = (o.company, o.title, o.description, language, o.address, o.url)
        try:
            pdf = rendered_letter(self.profile, offer, text, self.state.clock().date())
        except Exception as error:  # a FillingError's message holds no candidate data
            why = str(error) if isinstance(error, FillingError) else type(error).__name__
            raise FileNotReady(f"The new letter could not be rendered: {why}") from error
        self.letters[answer_id] = text, pdf

    def __call__(self, session: Session, app: Application, answer: DraftAnswer) -> None:
        text, pdf = self.letters.get(answer.id, (None, b""))
        path = self.state.data_dir / "applications" / str(app.id) / LETTER_PDF
        refill(session, app, answer, (path, pdf) if text == answer.text else None)


def refill(
    session: Session,
    app: Application,
    answer: DraftAnswer,
    letter: tuple[Path, bytes] | None = None,
) -> None:
    """Hand the page an answer adjusted on a copilot application past drafted: accepted, as
    copilot's gate accepts it, its field's fill action takes the new text, its report goes, so
    the next post sends it, and filled_fields says it, for the send's comparison. Takes the
    database's write lock, then reads the application again: a report kept meanwhile stays.
    letter: the file of a letter its field takes as one, and its new PDF, attached again.
    On a form code does not fill (code_read), the page is handed nothing: the candidate copies
    or attaches it there (ADR 0023), so filled_fields still says what the page was given. The
    plan takes it all the same, for a fill again, with the texts it replaces (_replacing).
    Raises DraftingError once it is sent or dropped, while the fill is planned (the plan would
    keep the old text), and for a text no field takes (none, a letter's file with no new PDF):
    the answer keeps its text."""
    if app.by_hand_at is not None or app.state in EARLY:
        return
    hold_write_lock(session)
    session.refresh(app)
    if app.state in ENDED_STATES:  # sent or dropped while it was drafted again
        raise DraftingError(f"Application {app.id} is {app.state}: its texts are closed.")
    text, fields = answer.edited_text or answer.text, app.fields_to_fill
    at = {read: index for index, read in app.read_at.items()}.get(answer.field_index)
    if app.fill_plan is None and app.fill_error is None and app.copilot_taken_over_at is None:
        raise DraftingError(f"Application {app.id}'s fill is being planned: adjust it after.")
    keys = page_keys(fields)  # a file of a turned page is never attached again
    there = at in keys or not app.code_read  # the candidate may go back to a turned page
    attached = at is not None and there and letter is not None and _takes_file(answer, fields[at])
    typed = at is not None and fields[at]["type"] in ("text", "number", "textarea")
    if at is None or not text or not (typed or attached):
        raise DraftingError(f"Answer {answer.id} has no text a field takes: it keeps its text.")
    if attached and letter is not None:
        _replace(session, *letter)
    answer.status = AnswerStatus.ACCEPTED
    kind, value = ("attach", COVER_LETTER) if attached else ("fill", text)
    action = {"field": at, "label": fields[at]["label"], "kind": kind, "value": value}
    action = _replacing(app, action)
    if app.fill_plan is not None:
        app.fill_plan = _planned(app.fill_plan, action)
    if not app.code_read:
        return
    if app.code_fill_reports is not None:  # its report is under its index in the fields to fill
        app.code_fill_reports = _unreported(app.code_fill_reports, keys.get(at), attached)
    if app.filled_fields is not None and not attached:  # a file keeps its name
        app.filled_fields = [
            e | {"value": text} if e["field"] == at else e for e in app.filled_fields
        ]


def _unreported(reports: dict[str, str], key: str | None, file: bool) -> dict[str, str]:
    """reports without the field's; a new file is marked, as a report of the old one may still
    come, and a new text where code types the saved ones (applai.apply.code_fill)."""
    kept = {k: v for k, v in reports.items() if k != key}
    if file:
        return kept | {f"{NEW_FILE}{key}": "replaced"}
    return kept | {f"{SAVED}{key}": "adjusted"} if key and SAVED in kept else kept


def _entry(app: Application, page: list[dict[str, Any]], at: int) -> dict[str, Any] | None:
    """The entry of the field at in a page saved from the tab, the n-th of its label, when the
    page shows a text there."""
    fields = app.fields_to_fill
    label = fields[at]["label"]
    nth = sum(field["label"] == label for field in fields[:at])
    shown = [entry for entry in page if entry["label"] == label][nth : nth + 1]
    return next((e for e in shown if isinstance(e.get("value"), str) and e["value"].strip()), None)


def _replacing(app: Application, action: dict[str, Any]) -> dict[str, Any]:
    """The action of a new text, the one saved from the page dropped: a fill again types the new
    one over it. In a page code does not fill, or whose fill failed, the old text stays and is
    saved again each minute: the action keeps, as replaces, the texts the page may show, for
    drop_replaced; the saved entry does when the plan itself failed."""
    if action["kind"] != "fill":
        return action
    at, saved, texts = action["field"], deepcopy(app.copilot_saved or []), list[str]()
    for page in saved:
        if entry := _entry(app, page["fields"], at):
            texts.append(entry["value"])
            if app.fill_plan is None:
                entry["replaces"] = [*entry.get("replaces", []), entry["value"]]
            entry["value"] = None
    if texts:
        app.copilot_saved = saved
    if app.code_read and app.fill_error is None:
        return action
    for planned in app.fill_plan or []:
        if planned["field"] == at and planned["kind"] == "fill":
            texts += [*planned.get("replaces", []), planned["value"]]
    old = [text for text in dict.fromkeys(texts) if text.split() != action["value"].split()]
    return action | {"replaces": old}


def drop_replaced(app: Application, page: list[dict[str, Any]]) -> None:
    """Empty, in a page about to be saved, the texts a new one replaces: the candidate did not
    type them since. Another text there ends that: an old one read later was put back by them,
    and is kept (one put back before a save read the page in between is not told apart). A fill
    stored ends it too, in the fields it filled (applai.form.fill_queue.form_filled). The caller
    holds the write lock."""
    plan = [dict(action) for action in app.fill_plan or []]
    for action in plan:
        entry = _entry(app, page, action["field"]) if "replaces" in action else None
        if entry is None:
            continue
        if entry["value"].split() in [text.split() for text in action["replaces"]]:
            entry["value"] = None
        elif app.fill_again_at is None:  # else the agent's run is held to the plan it was given
            del action["replaces"]
    if plan != (app.fill_plan or []):
        app.fill_plan = plan
    for saved in app.copilot_saved or []:  # those adjusted while the application had no plan
        if [f["label"] for f in saved["fields"]] != [f["label"] for f in page]:
            continue
        for old, new in zip(saved["fields"], page, strict=True):
            texts = [text.split() for text in old.get("replaces", [])]
            if isinstance(new.get("value"), str) and new["value"].split() in texts:
                new.update(value=None, replaces=old["replaces"])


def _planned(plan: list[dict[str, Any]], action: dict[str, Any]) -> list[dict[str, Any]]:
    """The plan with the action in its field's place; a letter's file goes after the CV's, when
    the field holds both."""
    file = action["kind"] == "attach"
    kept = [
        a for a in plan if a["field"] != action["field"] or (file and a["value"] != action["value"])
    ]
    return sorted([*kept, action], key=lambda a: a["field"])


def _takes_file(answer: DraftAnswer, field: dict[str, Any]) -> bool:
    return answer.kind == COVER_LETTER and field["type"] == "file"


def _replace(session: Session, path: Path, pdf: bytes) -> None:
    """Replace the file whole, as the loop may be reading it; the old one is put back if the
    session's transaction does not commit. Raises FileNotReady when it cannot be written."""
    temporary = path.with_name(f"{path.name}.tmp")

    def write(content: bytes) -> None:
        temporary.write_bytes(content)
        os.replace(temporary, path)

    def put_back(_: Session) -> None:
        path.unlink(missing_ok=True) if old is None else write(old)

    try:
        old = path.read_bytes() if path.is_file() else None
        path.parent.mkdir(parents=True, exist_ok=True)
        write(pdf)
    except OSError as error:
        why = type(error).__name__
        raise FileNotReady(f"The new letter's PDF could not be written: {why}.") from error
    event.listen(session, "after_rollback", put_back, once=True)
