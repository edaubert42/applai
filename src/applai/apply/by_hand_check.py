"""« Vérifier » on a by-hand application's page: applAI renders the CV its CV block chooses and its
letter's last version, and checks them as applai check does (applai.form.sent_check.check_read).

With no blocking problem their hashes are recorded, so applai sent accepts them, and their bytes are
kept under applications/<id>/checked/ with what made them: the CV's title, contract, language and
photo; the letter's text and language. A download serves the kept bytes while what makes them is
unchanged (a letter dated the day it was checked), and renders anew otherwise, for the screen to
ask for a new check; a profile edit is no change. With no letter yet, the CV alone is checked.
Never sends (ADR 0003)."""

import json
import os
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentRunner
from applai.apply import by_hand
from applai.form.fill_files import CV, LETTER_PREFIX, Slot
from applai.form.review import agent
from applai.form.review.problems import ReviewProblem
from applai.form.sent import FILES, file_hash
from applai.form.sent_check import check_read
from applai.models import Application, Offer
from applai.profile import Profile
from applai.texts.cv import Lang, cv_name
from applai.texts.cv_generate import Contract, generate_cv
from applai.texts.cv_tailoring import store
from applai.texts.draft.answer import COVER_LETTER
from applai.texts.drafting import drafts_open
from applai.texts.gate.decision import NotFound

CHECKED_DIR, MADE = "checked", "made.json"  # in the application's directory


class CvChoice(BaseModel):
    """The CV block's choice, as GET /api/cv takes it."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(max_length=200)
    contract: Contract
    lang: Lang
    photo: bool


class Checked(BaseModel):
    """The problems, the code's first as applai check gives them, and what was checked: the CV's
    choice and the letter's text, none before a letter. The screen asks for a new check once
    they are no longer what it shows."""

    problems: list[ReviewProblem]
    cv: CvChoice
    letter: str | None


class LetterTooLong(Exception):
    def __init__(self, pages: int) -> None:
        super().__init__(f"La lettre fait {pages} pages : raccourcis-la.")


def checked_dir(data_dir: Path, application_id: int) -> Path:
    return data_dir / "applications" / str(application_id) / CHECKED_DIR


def check(
    runner: AgentRunner, engine: Engine, data_dir: Path, user_id: int, application_id: int,
    cv: CvChoice, profile: Profile, day: date,
) -> Checked:  # fmt: skip
    """Render the by-hand application's CV for cv and its letter dated day, check them, and keep
    them when no problem blocks. Under the Review agent's lock: AlreadyRunning while a check runs.
    Raises NotFound, NotByHand, TitleRefused and CvError (generate_cv), LetterTooLong, and
    SentError when the Review agent fails: then nothing is recorded nor kept."""
    with runner.lock(agent.AGENT, application_id=application_id):
        with Session(engine) as session:
            application = session.get(Application, application_id)
            if application is None or application.user_id != user_id:
                raise NotFound(application_id)
            if application.by_hand_at is None or not drafts_open(application):
                raise by_hand.NotByHand(application_id)
            offer_url = session.get_one(Offer, application.offer_id).url
            letter = by_hand.letter_pdf(session, application, profile, day)
            letter_made = _letter_made(session, application)
        pdf, name = generate_cv(data_dir, profile, cv.title, cv.contract, cv.lang, cv.photo)
        read = {FILES[CV]: (Path(name), pdf)}
        made: dict[Slot, dict[str, Any]] = {CV: cv.model_dump()}
        if letter is not None and letter_made is not None:
            if letter.checks.pages != 1:
                raise LetterTooLong(letter.checks.pages)
            name = cv_name(profile.identity, LETTER_PREFIX[letter_made["lang"]])
            read[FILES[COVER_LETTER]] = (Path(name), letter.pdf)
            made[COVER_LETTER] = letter_made
        problems = check_read(runner, engine, user_id, profile, offer_url, read)
        if not any(problem.severity == "blocking" for problem in problems):
            _keep(checked_dir(data_dir, application_id), read, made)
    letter_text = made[COVER_LETTER]["text"] if COVER_LETTER in made else None
    return Checked(problems=problems, cv=cv, letter=letter_text)


def kept_file(
    data_dir: Path, application_id: int, slot: Slot, made: dict[str, Any]
) -> bytes | None:
    """The bytes the last check kept for the slot, when made from made and unchanged since."""
    folder = checked_dir(data_dir, application_id)
    try:
        entry = json.loads((folder / MADE).read_bytes()).get(slot)
        content = (folder / FILES[slot]).read_bytes()
    except (OSError, ValueError):
        return None
    if entry is None or entry["made"] != made or entry["sha256"] != file_hash(content):
        return None
    return content


def keep_cv(session: Session, application: Application, data_dir: Path) -> None:
    """Give an application resumed (by_hand.hand_over) the CV its last check kept, by its title,
    contract and photo, in place of one tailored before: no other is tailored. Nothing without one,
    or in another language than the application's."""
    try:
        made = json.loads((checked_dir(data_dir, application.id) / MADE).read_bytes())[CV]["made"]
    except (OSError, ValueError, KeyError):
        return
    kept = kept_file(data_dir, application.id, CV, made) is not None
    cv = CvChoice.model_validate(made)
    if kept and cv.lang == application.copilot_language:
        store(session, application, None)  # an earlier tailoring's changes are not on it
        application.cv_headline, application.cv_error = cv.title.strip(), None
        application.cv_contract = cv.contract
        application.cv_photo = application.copilot_photo = "with" if cv.photo else "without"


def kept_letter(session: Session, data_dir: Path, application: Application) -> bytes | None:
    """The letter the last check kept, while its text and language are those checked."""
    made = _letter_made(session, application)
    return None if made is None else kept_file(data_dir, application.id, COVER_LETTER, made)


def _letter_made(session: Session, application: Application) -> dict[str, Any] | None:
    made = by_hand.letter_made(session, application)
    return None if made is None else {"text": made[0], "lang": made[1]}


def _keep(folder: Path, read: dict[str, tuple[Path, bytes]], made: dict[Slot, Any]) -> None:
    """Replace each file, then made.json with each one's hash: a download meanwhile serves a file
    only when its hash is the one made.json gives (kept_file)."""
    folder.mkdir(parents=True, exist_ok=True)
    kept: dict[str, Any] = {}
    for slot, inputs in made.items():
        content = read[FILES[slot]][1]
        _replace(folder / FILES[slot], content)
        kept[slot] = {"made": inputs, "sha256": file_hash(content)}
    _replace(folder / MADE, json.dumps(kept, ensure_ascii=False).encode())


def _replace(path: Path, content: bytes) -> None:
    temporary = path.with_name(f"{path.name}.tmp")  # one check at a time: under the lock
    temporary.write_bytes(content)
    os.replace(temporary, path)
