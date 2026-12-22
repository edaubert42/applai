"""What runs after what when the extension asks for the locks: the next fill (ADR 0018). The ask
(applai.api.browser) hands fill_next to its background tasks; the stages are applai.form.fill_queue
(who waits, who has room) and applai.form.form_filler (the agent)."""

from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import State

from applai.agents import AgentRunner, AlreadyRunning
from applai.form import fill_queue, form_filler
from applai.form.fill_queue import FORM_FILLER
from applai.models import LOCAL_USER_ID, Application
from applai.orchestrator import ApplicationState
from applai.pipeline.review import review_in_background
from applai.settings import SettingsError
from applai.texts.form_reader import AGENT as FORM_READER


def fill_next(state: State) -> None:
    """Run the form_filler agent, in the background of an ask for the locks, on the first form
    whose fill is planned and that no run holds, within the caps of applai.settings; one per
    ask. Not in the demo, nor without the watch or applAI's address. A cap applAI cannot use
    stops that application with its code (fill_error); a form another run holds waits for the
    next ask."""
    if state.watch is None or state.address is None:
        return
    runner: AgentRunner = state.watch.runner
    with Session(state.engine) as session:
        read = session.scalars(
            select(Application)
            .where(Application.user_id == LOCAL_USER_ID)
            .where(
                (Application.state == ApplicationState.ANSWERS_CHECKED)
                | Application.fill_again_at.is_not(None)
            )
            .order_by(Application.id)
        )
        waiting = [a.id for a in read if fill_queue.waiting(a)]
    for application_id in waiting:
        try:
            lock = runner.lock(FORM_FILLER, application_id=application_id)
        except AlreadyRunning:
            continue  # its run goes on: never two on one application
        if runner.held(FORM_READER, lock.on):  # its form is read again: that read ends first
            lock.release()
            continue
        started = False
        try:
            try:
                room = fill_queue.room(runner, state.engine, state.data_dir, application_id)
            except SettingsError:
                with Session(state.engine) as written, written.begin():
                    application = written.get_one(Application, application_id)
                    if fill_queue.waiting(application):
                        application.fill_error = form_filler.SETTINGS
                room = False
            if room:
                started = True  # the run holds the lock now, and releases it
                form_filler.fill_in_chrome(
                    state.engine,
                    state.data_dir,
                    runner,
                    application_id,
                    state.address,
                    lock,
                    state.clock,
                    review_in_background,
                )
        finally:
            if not started:
                lock.release()  # whatever raised: no lock leaks, the next ask retries
        return
