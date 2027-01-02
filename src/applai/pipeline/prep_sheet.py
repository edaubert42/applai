"""The prep sheet of an interview round, prepared in the background once the round is stored, then
only when the candidate asks (applai.api.applications, and applai.pipeline.scan for a round a mail
added; the agent: applai.texts.prep_sheet).

Each round has its own lock: two starts that overlap make one sheet, and two rounds of one
application do not wait for each other. From its start the round's prep_error is interrupted, which
a restart meanwhile leaves; the run's end replaces it by the sheet or by why there is none, and an
older sheet stays until then. A round no longer planned, or of an application no longer sent or
archived, gets neither. Nothing tries again by itself.
"""

from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner, AlreadyRunning
from applai.database import hold_write_lock
from applai.form.sent import sent_answers, sent_file
from applai.form.sent_check import pages
from applai.models import AgentRun, Application, InterviewRound, Offer, SendCorrection
from applai.orchestrator import ApplicationState
from applai.profile import ProfileError, load_profile
from applai.run_lock import RunLock
from applai.texts.draft.agent import prompt_written
from applai.texts.prep_sheet import (
    AGENT,
    NO_DESCRIPTION,
    SHEET_REFUSED,
    sheet_problem,
    sheet_spec,
    stored,
)
from applai.trace import INTERRUPTED, UNEXPECTED
from applai.training import debrief

_LOCK = f"{AGENT}:"  # then the round's id


class _NotPrepared(Exception):
    """Why a round gets no sheet: the code its prep_error keeps, naming facts by id alone."""


def lock(runner: AgentRunner, application_id: int, round_id: int) -> RunLock:
    """Mark the round's sheet as being prepared, or raise AlreadyRunning."""
    return runner.lock(f"{_LOCK}{round_id}", application_id=application_id)


def preparing(runner: AgentRunner) -> set[int]:
    """The rounds whose sheet is being prepared now. Asked before the rounds are read, so that one
    whose run ends meanwhile still reads as being prepared, never as interrupted."""
    return {int(name.removeprefix(_LOCK)) for name in runner.locked() if name.startswith(_LOCK)}


def prepare_in_background(
    database: Engine, data_dir: Path, runner: AgentRunner, round_id: int, lock: RunLock
) -> None:
    """Prepare the round's sheet; lock, the one on it, is released at the end, however it ends. A
    failure is kept as its prep_error."""
    with lock:
        try:
            _prepare(database, data_dir, runner, round_id)
            return
        except AgentError as error:
            failure = error.kind.value
        except (ProfileError, _NotPrepared) as error:  # no value of the profile in either
            failure = str(error)
        except Exception:
            failure = UNEXPECTED
        _write(database, round_id, failure)


def prepare_added(
    database: Engine, data_dir: Path, runner: AgentRunner, application_id: int, round_id: int
) -> None:
    """Prepare the sheet of a round a mail added, before the scan that read the mail goes on: it
    runs in the background already."""
    try:
        held = lock(runner, application_id, round_id)
    except AlreadyRunning:  # the candidate asked first: that run's sheet stands
        return
    prepare_in_background(database, data_dir, runner, round_id, held)


def _write(
    database: Engine, round_id: int, error: str | None, sheet: dict[str, Any] | None = None
) -> bool:
    """Keep error as the round's prep_error, and the sheet when there is one, under the write lock.
    Whether the round still gets a sheet: else it keeps the one it had, with no error."""
    with Session(database) as session, session.begin():
        hold_write_lock(session)
        round = session.get(InterviewRound, round_id)
        if round is None:  # deleted
            return False
        application = session.get_one(Application, round.application_id)
        going = application.state == ApplicationState.SENT and application.archived_at is None
        gets_one = going and round.status == "planned"
        round.prep_error = error if gets_one else None
        if gets_one and sheet is not None:
            round.prep_sheet = sheet
        return gets_one


def _prepare(database: Engine, data_dir: Path, runner: AgentRunner, round_id: int) -> None:
    if not _write(database, round_id, INTERRUPTED):
        return
    profile = load_profile(data_dir)
    with Session(database) as session:  # none is held open while the agent runs
        round = session.get_one(InterviewRound, round_id)
        application = session.get_one(Application, round.application_id)
        offer = session.get_one(Offer, application.offer_id)
        if not (offer.description or "").strip():  # its requirements would be made up
            raise _NotPrepared(NO_DESCRIPTION)
        kind, offer_id, application_id = round.kind, offer.id, application.id
        starts = round.starts_at or round.starts_on  # its day alone, when a mail gives no time
        spec = sheet_spec(
            {"title": offer.title, "company": offer.company, "description": offer.description},
            {
                "kind": kind,
                "starts_at": starts and starts.isoformat(),
                "ends_at": round.ends_at and round.ends_at.isoformat(),
                "person": round.person,
            },
            _texts_sent(session, data_dir, application_id) | _debriefs(session, round),
            [fact["text"] for fact in application.company_facts or []],
            profile,
        )
    result = runner.run_agent(
        spec, database=database, offer_id=offer_id, application_id=application_id
    )
    if problem := sheet_problem(result.output, profile):
        with Session(database) as session, session.begin():
            session.get_one(AgentRun, result.run_id).outcome = SHEET_REFUSED
        raise _NotPrepared(f"{SHEET_REFUSED}: {problem}")
    _write(database, round_id, None, stored(result.output, kind, profile))


def _debriefs(session: Session, round: InterviewRound) -> dict[str, list[dict[str, Any]]]:
    said = debrief.told(session, round)
    return {"earlier_debriefs": said} if said else {}


def _texts_sent(
    session: Session, data_dir: Path, application_id: int
) -> dict[str, list[dict[str, Any]]]:
    """The answers and the letter the company read: those kept of an application sent outside
    applAI (applai.form.sent), else applAI's own, with what the candidate changed of them in the
    tab before the send."""
    kept = sent_answers(data_dir, application_id)
    letter = sent_file(data_dir, application_id, "cover_letter")
    if kept or letter:
        texts = [{"label": q.label, "text": q.answer} for q in kept.questions] if kept else []
        read = "\n".join(pages(letter, letter.read_bytes())) if letter else None
        if text := (kept and kept.letter) or read:
            texts.append({"label": "cover_letter", "text": text})
        return {"texts_sent": texts}
    texts = prompt_written(session, application_id, -1)  # all of them: no field has this index
    # Compared without spaces: a form's box may turn a line break into one, or drop it.
    written = {"".join(text["text"].split()) for text in texts}
    corrections = session.scalars(
        select(SendCorrection)
        .where(SendCorrection.application_id == application_id, SendCorrection.sent.is_not(None))
        .order_by(SendCorrection.id)
    )
    # Not matched to their text by a label two fields may share; a phone or a salary is no text.
    changed = [
        {"label": c.label, "filled": c.filled, "sent": c.sent or ""}
        for c in corrections
        if "".join(c.filled.split()) in written
    ]
    return {"texts_sent": texts} | ({"changed_before_sending": changed} if changed else {})
