"""CV tailoring again (« Rouvrir les réponses »): an application whose tailoring was dropped at
render, or failed, is tailored again, its texts and their decisions kept (applai.api.form)."""

from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner
from applai.models import Application
from applai.orchestrator import ApplicationState
from applai.profile import ProfileError, load_profile
from applai.run_lock import RunLock
from applai.settings import SettingsError, cv_reword_bullets
from applai.texts.cv_tailoring import AGENT, ask, store


def tailor_again(
    database: Engine, data_dir: Path, runner: AgentRunner, application_id: int, lock: RunLock
) -> None:
    """Run CV tailoring again on a drafted application without one, in the background. lock,
    CV tailoring's on it, is released at the end, however it ends. A failure is kept as its
    draft_error, and it stays drafted; a success clears its cv_error (applai.pipeline.cv_tailoring).
    What the run keeps is stored only while the application
    is still drafted; a title line or an intro the candidate set meanwhile
    (applai.texts.gate.cv.edit_cv_headline, applai.form.cv_headline.edit_intro) is kept with the
    agent's changes."""
    with lock:
        tailored, failure = None, ""
        try:
            profile = load_profile(data_dir)
            if profile.cv_sources is None:  # nothing to tailor: the CV is a file of its own
                return
            reword = cv_reword_bullets(data_dir)
            tailored = ask(runner, database, data_dir, application_id, profile, reword)
        except Exception as error:  # a known error's message holds no candidate data
            known = isinstance(error, AgentError | ProfileError | SettingsError)
            failure = str(error) if known else f"agent {AGENT} failed: {type(error).__name__}"
        with Session(database) as session, session.begin():
            application = session.get_one(Application, application_id)
            if application.state != ApplicationState.DRAFTED:  # the gate closed meanwhile
                return
            if tailored is None:
                application.draft_error = failure
                return
            headline = application.cv_headline or tailored.headline
            store(session, application, tailored)
            application.cv_headline, application.cv_warning = headline, None
            application.cv_error = None
