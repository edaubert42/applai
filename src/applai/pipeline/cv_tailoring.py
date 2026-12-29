"""Copilot's CV tailoring, started at the click beside the form's read and Drafting, under its own
lock (#1094). What it keeps is stored accepted, as copilot's answers gate accepts it, and the CV is
rendered at once for the extension to show; a failure is kept as the application's cv_error,
cleared on success, and the fill goes on with the untailored CV. Drafting skips the tailoring of a
copilot application (applai.texts.drafting), and the plan after copilot's answers gate waits for
this one (applai.pipeline.drafting)."""

import time
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner, AlreadyRunning
from applai.form.filling import FillingError, write_cv
from applai.models import Application, Offer
from applai.orchestrator import ENDED_STATES, ApplicationState
from applai.profile import ProfileError, load_profile
from applai.run_lock import RunLock, locked_subject
from applai.settings import SettingsError, cv_reword_bullets
from applai.texts.cv_tailoring import AGENT, ask, store
from applai.texts.draft.answer import AnswerStatus
from applai.texts.pdf.cv_source import CvError

WAIT_S = 0.2
_NOT_DRAFTED = (ApplicationState.CREATED, ApplicationState.FORM_CAPTURED)
_KNOWN = (AgentError, ProfileError, SettingsError, CvError, FillingError)


def lock_at_click(runner: AgentRunner, application: Application) -> RunLock | None:
    """The tailoring's lock on a clicked application whose CV is to tailor: one not drafted yet
    with no tailoring kept, or whose last tailoring failed, its cv_error then cleared in the
    caller's session; None when it needs none or a tailoring runs on it already."""
    not_drafted = application.state in _NOT_DRAFTED and application.cv_photo is None
    if not not_drafted and application.cv_error is None:
        return None
    try:
        lock = runner.lock(AGENT, application_id=application.id)
    except AlreadyRunning:  # that run's result stands: this click starts none
        return None
    application.cv_error = None
    return lock


def tailor_in_background(
    database: Engine, data_dir: Path, runner: AgentRunner, application_id: int, lock: RunLock
) -> None:
    """Tailor the application's CV and render it; lock, the tailoring's on it, is released at
    the end, however it ends. A failure is kept as its cv_error."""
    with lock:
        try:
            _tailor(database, data_dir, runner, application_id)
        except Exception as error:  # a known error's message holds no candidate data
            known = isinstance(error, _KNOWN)
            failure = str(error) if known else f"agent {AGENT} failed: {type(error).__name__}"
            with Session(database) as session, session.begin():
                session.get_one(Application, application_id).cv_error = failure


def _tailor(database: Engine, data_dir: Path, runner: AgentRunner, application_id: int) -> None:
    profile = load_profile(data_dir)
    if profile.cv_sources is None:  # nothing to tailor: the CV is a file of its own
        return
    tailored = ask(runner, database, data_dir, application_id, profile, cv_reword_bullets(data_dir))
    with Session(database) as session, session.begin():
        application = session.get_one(Application, application_id)
        if application.state in ENDED_STATES:  # sent or dropped meanwhile: nothing changes
            return
        for change in tailored.changes:
            change.status = AnswerStatus.ACCEPTED
        store(session, application, tailored)
        application.cv_error = None
        offer = session.get_one(Offer, application.offer_id)
        text = (offer.title, offer.description, offer.contract)
        language = application.copilot_language
    write_cv(database, data_dir, application_id, profile, text, language)


def wait(runner: AgentRunner, application_id: int) -> None:
    """Return once no CV tailoring holds its lock on the application, so that the plan renders
    the CV it kept; at once when none runs."""
    while runner.held(AGENT, locked_subject(application_id=application_id)):
        time.sleep(WAIT_S)
