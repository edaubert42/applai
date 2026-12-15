"""What was sent outside applAI, kept with its application: the CV, the cover letter, the answers.

applai sent --offer-url URL --cv PDF [--letter PDF] [--answers JSON] copies them to
applications/<id>/sent/ in the data directory, under fixed names, for the application of the
offer at URL; the Final validation screen shows them. Their own folder keeps them apart from
the files applAI's stages write. Every file is checked before any is copied, so a refused one
keeps nothing; keeping the same files again replaces them. The answers are a SentAnswers JSON.
A file applai check did not pass (applai.form.sent_check), its SHA-256 not in record_checked's
list, is refused.
"""

import hashlib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.database import hold_write_lock
from applai.form.filling import Slot
from applai.models import Application, Offer

SENT_DIR = "sent"  # in the application's directory
FILES: dict[Slot, str] = {"cv": "cv.pdf", "cover_letter": "cover_letter.pdf"}
ANSWERS = "answers.json"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SentQuestion(_Strict):
    label: str
    answer: str


class SentField(_Strict):
    """A short field of the form; a consent is a checkbox, so it has checked and no value."""

    group: Literal["identity", "situation", "links", "short", "consent"]
    label: str
    value: str = ""
    checked: bool | None = None
    required: bool = False


class SentAnswers(_Strict):
    letter: str | None = None  # a letter pasted in a field of the form, not attached
    questions: list[SentQuestion] = []
    fields: list[SentField] = []
    notes: list[str] = []  # the candidate's own notes, not sent


class SentError(Exception):
    """Files the candidate's sent application cannot keep."""


def sent_dir(data_dir: Path, application_id: int) -> Path:
    return data_dir / "applications" / str(application_id) / SENT_DIR


def sent_file(data_dir: Path, application_id: int, slot: Slot) -> Path | None:
    """The kept PDF of a slot, or None."""
    path = sent_dir(data_dir, application_id) / FILES[slot]
    return path if path.is_file() else None


def sent_slots(data_dir: Path, application_id: int) -> list[Slot]:
    """The slots whose PDF is kept, in FILES order."""
    return [slot for slot in FILES if sent_file(data_dir, application_id, slot)]


def sent_answers(data_dir: Path, application_id: int) -> SentAnswers | None:
    path = sent_dir(data_dir, application_id) / ANSWERS
    return SentAnswers.model_validate_json(path.read_bytes()) if path.is_file() else None


def application_of(session: Session, user_id: int, offer_url: str) -> Application:
    """The candidate's application of the offer at offer_url; SentError when there is none."""
    application = session.scalar(
        select(Application)
        .join(Offer, Offer.id == Application.offer_id)
        .where(Application.user_id == user_id, Offer.url == offer_url)
    )
    if application is None:
        raise SentError(f"There is no application for {offer_url}.")
    return application


def read_files(files: dict[Slot, Path], answers: Path | None) -> dict[str, tuple[Path, bytes]]:
    """Each file, by the name it is kept under, with its bytes, read once; SentError for one
    missing, a CV or letter that is not a PDF, answers that are not a SentAnswers JSON."""
    names = {source: FILES[slot] for slot, source in files.items()}
    if answers is not None:
        names[answers] = ANSWERS
    for source in names:
        if not source.is_file():
            raise SentError(f"{source} does not exist.")
    read: dict[str, tuple[Path, bytes]] = {}
    for source, name in names.items():
        content = source.read_bytes()
        if name == ANSWERS:
            try:
                SentAnswers.model_validate_json(content)
            except ValidationError as error:
                raise SentError(f"{source} is not a SentAnswers JSON: {error}") from error
        elif not content.startswith(b"%PDF"):
            raise SentError(f"{source} is not a PDF.")
        read[name] = source, content
    return read


def file_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def record_checked(engine: Engine, application_id: int, contents: list[bytes]) -> None:
    """Record the SHA-256 of each content as checked, with those already recorded: read under
    the write lock, so an overlapping check's are never replaced."""
    with Session(engine) as session, session.begin():
        hold_write_lock(session)
        application = session.get_one(Application, application_id)
        checked = {*(application.checked_files or []), *map(file_hash, contents)}
        application.checked_files = sorted(checked)


def keep(
    session: Session,
    user_id: int,
    data_dir: Path,
    offer_url: str,
    files: dict[Slot, Path],
    answers: Path | None = None,
) -> Path:
    """Copy what was sent for the application of the offer at offer_url; returns the folder.
    Only files applai check passed (applai.form.sent_check), byte for byte, are kept."""
    application = application_of(session, user_id, offer_url)
    read = read_files(files, answers)
    checked = set(application.checked_files or [])
    for source, content in read.values():
        if file_hash(content) not in checked:
            raise SentError(f"{source} was not checked: run applai check with it first.")
    folder = sent_dir(data_dir, application.id)
    folder.mkdir(parents=True, exist_ok=True)
    for name, (_, content) in read.items():
        (folder / name).write_bytes(content)
    return folder
