"""What was sent outside applAI, kept with its application: the CV, the cover letter, the answers.

applai sent --offer-url URL --cv PDF [--letter PDF] [--answers JSON] copies them to
applications/<id>/sent/ in the data directory, under fixed names, for the application of the
offer at URL; the Final validation screen shows them. Their own folder keeps them apart from
the files applAI's stages write. Every file is checked before any is copied, so a refused one
keeps nothing; keeping the same files again replaces them. The answers are a SentAnswers JSON.
"""

import shutil
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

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


def keep(
    session: Session,
    user_id: int,
    data_dir: Path,
    offer_url: str,
    files: dict[Slot, Path],
    answers: Path | None = None,
) -> Path:
    """Copy what was sent for the application of the offer at offer_url; returns the folder."""
    application_id = session.scalar(
        select(Application.id)
        .join(Offer, Offer.id == Application.offer_id)
        .where(Application.user_id == user_id, Offer.url == offer_url)
    )
    if application_id is None:
        raise SentError(f"There is no application for {offer_url}.")
    copies = {source: FILES[slot] for slot, source in files.items()}
    if answers is not None:
        copies[answers] = ANSWERS
    for source in copies:
        if not source.is_file():
            raise SentError(f"{source} does not exist.")
    for source, name in copies.items():
        if name == ANSWERS:
            try:
                SentAnswers.model_validate_json(source.read_bytes())
            except ValidationError as error:
                raise SentError(f"{source} is not a SentAnswers JSON: {error}") from error
        elif not source.read_bytes().startswith(b"%PDF"):
            raise SentError(f"{source} is not a PDF.")
    folder = sent_dir(data_dir, application_id)
    folder.mkdir(parents=True, exist_ok=True)
    for source, name in copies.items():
        shutil.copyfile(source, folder / name)
    return folder
