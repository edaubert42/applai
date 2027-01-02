"""What Review reads of a filled form, and the problems code finds in it.

Code flags as blocking an empty required field (a required choice the form_filler left blank
too), the cover letter's field or the CV's left empty, even when optional (missing_slots), a CV
attached whose title line was not tailored, the site's CV card of another day than the fill
(another application's), and the offer's gender marker in any text sent; the form gate refuses
them (applai.form.validation). A required field the form_filler met on a page the form_reader did
not reach is blocking too, an optional one a warning: the candidate fills them in the tab, and the
form gate takes a note saying so; an entry the site left in error blocks, note or not.
"""

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from applai.form.code_fields import unlisted_choices
from applai.form.cv_headline import source_line
from applai.form.fill_files import CV, LETTER_PREFIX, PHOTO, Slot
from applai.models import Application
from applai.orchestrator import FILL_AGAIN_STATES
from applai.profile import Profile
from applai.text import GENDER_MARKER, fold
from applai.texts.cv import offer_language
from applai.texts.draft.answer import COVER_LETTER
from applai.texts.draft.fields import CV_LABEL, STREET, is_photo
from applai.texts.letter import letter_subject

# The problems code finds, each blocking; the page words them ("message.<code>").
REQUIRED_EMPTY, NOT_TAILORED, GENDER = "required_empty", "cv_title_not_tailored", "gender_marker"
LETTER_MISSING, CV_MISSING = "letter_missing", "cv_missing"  # their field optional, left empty
UNFILLED = "unfilled"  # an optional field the form_filler reports it could not fill
CV_OTHER_DAY = "cv_not_this_application"  # the site's CV card is of another day (fill_cv_date)
NO_PHOTO = "Pas de photo : cv/photo.jpg est absent."  # a photo field left empty, as shown
UNREAD = "unread_field"  # "unread_field:<page>": blocking when required, else a warning
SITE_ENTRY = "site_entry_error"  # an entry the site opened from the CV, left in error


class ReviewProblem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    severity: Literal["blocking", "warning"]
    field: str
    message: str


class ReviewedField(BaseModel):
    field: int
    label: str
    type: str
    required: bool
    value: str | list[str] | None = None
    file: list[str] = []  # the names of the files it holds
    unfilled: str | None = None
    slots: list[Slot] = []  # the files Filling attaches to it, in order: the CV, then the letter
    # What Drafting answered here (applai.texts.draft.fields); set by read_review only.
    drafted: Literal["question", "letter"] | None = None
    asked: bool = False  # a street no source fills: the candidate answers it; set by read_review


def merged_fields(
    form_fields: list[dict[str, Any]] | None,
    filled_fields: list[dict[str, Any]] | None,
    fill_plan: list[dict[str, Any]] | None = None,
) -> list[ReviewedField]:
    """Combine captured field definitions with the actual values reported by Filling: a file
    one name, as a fill before #905 stored it, or several. A photo field the plan gives no photo
    (the candidate has none) says so, whatever the fill reported."""
    by_i = {entry["field"]: entry for entry in (filled_fields or [])}
    slots: dict[int, list[Slot]] = {}
    photos: set[int] = set()
    for a in fill_plan or []:
        if a.get("kind") == "attach" and a.get("value") in (CV, COVER_LETTER):
            slots.setdefault(a["field"], []).append(a["value"])
        elif a.get("kind") == "attach" and a.get("value") == PHOTO:
            photos.add(a["field"])
    return [
        ReviewedField(
            field=i, label=s["label"], type=s["type"], required=bool(s.get("required", False)),
            value=by_i.get(i, {}).get("value"), file=_names(by_i.get(i, {}).get("file")),
            unfilled=NO_PHOTO if fill_plan is not None and is_photo(s) and i not in photos
            else by_i.get(i, {}).get("unfilled"), slots=slots.get(i, []),
        )
        for i, s in enumerate(form_fields or [])
    ]  # fmt: skip


def lists_without_choices(app: Application) -> int:
    """How many required lists the form's read holds no choice of (unlisted_choices) and the page
    of the last fill, when there is one, does not show with a value."""
    unlisted = unlisted_choices(app.form_fields or [])
    if not unlisted:
        return 0
    shown = merged_fields(app.fields_to_fill, app.filled_fields, app.fill_plan)
    held = {read for index, read in app.read_at.items() if not _empty(shown[index])}
    return len(unlisted - held)


def _names(file: str | list[str] | None) -> list[str]:
    """A filled field's file names: one, as a fill before #905 stored it, or several."""
    return [file] if isinstance(file, str) else list(file or [])


def street_asked(app: Application, fields: list[ReviewedField]) -> list[int]:
    """The street fields asked in Review (applai.form.street_answers): required, empty on the
    page, and no action of the plan fills them: the profile has no street."""
    planned = {action["field"] for action in app.fill_plan or []}
    return [
        f.field
        for f in fields
        if app.state in FILL_AGAIN_STATES
        and f.required
        and STREET.search(fold(f.label))
        and f.field not in planned
        and _empty(f)
    ]


def _empty(field: ReviewedField) -> bool:
    """Whether the fill left the field empty: unfilled, a file field with no file, else no value.
    A field Filling attaches several files to is not while it holds one: each is checked by
    its name (holds)."""
    if field.unfilled is not None and not (len(field.slots) > 1 and field.file):
        return True
    return not field.file if field.type == "file" else field.value in (None, "", [])


# The start of each slot's file name, as Filling serves it (fill_files.file_path).
# A field taking one file holds both in CV_<the letter's name> (form_filler.BOTH).
_LETTERS = [f"{prefix}_" for prefix in LETTER_PREFIX.values()]
_NAMED = {CV: ("CV_",), COVER_LETTER: (*_LETTERS, *(f"CV_{name}" for name in _LETTERS))}


def _named(field: ReviewedField, slot: Slot) -> str | None:
    """The name of the slot's file in the field: its first, or, when Filling attaches several
    files there, the one named for the slot; None when there is none."""
    several = len(field.slots) > 1
    names = [n for n in field.file if not several or n.startswith(_NAMED[slot])]
    return names[0] if names else None


def holds(field: ReviewedField, slot: Slot) -> bool:
    """Whether the field holds the slot's file, or, for a text field, its letter."""
    if field.slots and slot not in field.slots:
        return False  # Filling attached the other slot's file there: it is not this slot's
    return _named(field, slot) is not None if len(field.slots) > 1 else not _empty(field)


def missing_required(
    fields: list[ReviewedField], choices: list[dict[str, Any]] | None = None
) -> list[ReviewProblem]:
    """Deterministic code check: any empty required field is always blocking, and so is a
    required choice field the form_filler left blank (fill_choices), even when the page shows
    a value: a default no fact settles."""
    blank = {c["field"] for c in choices or [] if c["options"] is None or c.get("pending")}
    return [
        ReviewProblem(severity="blocking", field=f.label, message=REQUIRED_EMPTY)
        for f in fields
        if f.required and (f.field in blank or _empty(f))
    ]


def missing_slots(fields: list[ReviewedField], letter: int | None) -> list[ReviewProblem]:
    """Deterministic code check, blocking even when optional: the field Drafting gives the
    cover letter (drafted_fields' letter) left empty, and the CV's fields when none holds a
    file: those labeled a CV, else the first file field, as Filling picks it, the letter's
    when Filling attaches the CV there too. Other file fields left empty block nothing; a
    required field left empty is missing_required's."""
    files = [f for f in fields if f.type == "file" and (f.field != letter or CV in f.slots)
             and not is_photo({"type": f.type, "label": f.label})]  # fmt: skip
    cvs = [f for f in files if CV_LABEL.search(fold(f.label))] or files[:1]
    found: list[ReviewProblem] = []
    if cvs and not any(holds(f, CV) for f in cvs) and not any(_required_empty(f) for f in cvs):
        found.append(ReviewProblem(severity="blocking", field=cvs[0].label, message=CV_MISSING))
    if (
        letter is not None
        and not holds(fields[letter], COVER_LETTER)
        and not _required_empty(fields[letter])
    ):
        found.append(ReviewProblem(severity="blocking", field=fields[letter].label,
                                   message=LETTER_MISSING))  # fmt: skip
    return found


def _required_empty(field: ReviewedField) -> bool:
    return field.required and _empty(field)


def attachments(  # noqa: PLR0913 - each argument a fact Review reads, as review_form holds them
    data_dir: Path, profile: Profile, fields: list[ReviewedField],
    offer: tuple[str, str, str | None, str | None, str], cv_headline: str | None,
    letter: str | None, language: str | None = None, checked_contract: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    """What Filling attached, as sent. The CV's title line is the tailored one, else its
    source's for the offer's contract (applai.texts.cv_tailoring.chosen_source); a fixed CV, with no
    cv_sources, has none. The letter's subject and text are those it renders (applai.texts.letter).
    language is the one the candidate chose in the extension, if any; checked_contract, the CV's
    checked by hand."""
    company, title, description, contract, url = offer
    files = {slot: _named(f, slot) for f in fields for slot in f.slots}
    sent: dict[str, Any] = {}
    if CV in files:
        line = cv_headline
        offer_text = (title, description, contract)
        if source := source_line(data_dir, profile, offer_text, language, checked_contract):
            line = cv_headline + source[1] if cv_headline else source[0]
        sent[CV] = {"title_line": line, "tailored": cv_headline is not None, "file": files[CV]}
    if COVER_LETTER in files:
        lang = offer_language(title, description, ("fr", "en"), language)
        subject = letter_subject(title, lang, description, url)
        sent[COVER_LETTER] = {"company": company, "subject": subject, "text": letter,
                              "file": files[COVER_LETTER]}  # fmt: skip
    return sent


def code_problems(  # noqa: PLR0913 - each argument a fact Review reads, as review_form holds them
    fields: list[ReviewedField], answers: list[dict[str, Any]], attached: dict[str, Any],
    tailoring: bool, choices: list[dict[str, Any]] | None = None, cv_date: str | None = None,
    unread: list[dict[str, Any]] | None = None, letter_at: int | None = None,
) -> list[ReviewProblem]:  # fmt: skip
    """Deterministic code checks, each blocking: an empty required field, a required choice left
    blank among choices (missing_required); the letter's field, at letter_at, or the CV's left empty
    (missing_slots); any other field the form_filler left unfilled, a missing photo apart; a CV card
    of another day, cv_date (fill_files); with tailoring (cv_sources), a CV attached with its title
    line not tailored; the offer's gender marker in a filled text field, a checked answer, the CV's
    title line, the letter's subject or text. Each field of unread, on a page the form_reader did
    not reach, is one too, with its page: blocking when required, else a warning; one of an entry
    the site left in error (its error) is blocking. Each names its field, never the value."""
    labels = {slot: f.label for f in fields for slot in f.slots}
    cv, letter = attached.get(CV), attached.get(COVER_LETTER)
    found = missing_required(fields, choices) + missing_slots(fields, letter_at)
    flagged = {p.field for p in found}
    found += [ReviewProblem(severity="blocking", field=f.label, message=UNFILLED)
              for f in fields if f.unfilled not in (None, NO_PHOTO)  # no photo: nothing blocks
              and f.label not in flagged]  # fmt: skip
    found += [ReviewProblem(severity="blocking" if f["required"] or "error" in f else "warning",
                            field=f["label"], message=SITE_ENTRY if "error" in f
                            else f"{UNREAD}:{f['page']}") for f in unread or []]  # fmt: skip
    other = [ReviewProblem(severity="blocking", field=labels.get(CV, "CV"), message=CV_OTHER_DAY)]
    found += other if cv_date is not None else []  # another application's CV
    if cv and tailoring and not cv["tailored"]:
        found.append(ReviewProblem(severity="blocking", field=labels[CV], message=NOT_TAILORED))
    texts = [(f.label, f.value) for f in fields if f.type in ("text", "textarea")]
    texts += [(a["label"], a["text"]) for a in answers]
    if cv:
        texts.append((labels[CV], cv["title_line"]))
    if letter:
        texts += [(labels[COVER_LETTER], letter["subject"]), (labels[COVER_LETTER], letter["text"])]
    return found + [
        ReviewProblem(severity="blocking", field=label, message=GENDER)
        for label, text in texts
        if isinstance(text, str) and GENDER_MARKER.search(text)
    ]
