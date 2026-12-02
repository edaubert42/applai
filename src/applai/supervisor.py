"""The supervisor: code, no model, that looks at blocked applications every EVERY_S seconds.

An application is blocked when a stage failed: its draft_error, fill_error, review_error or
send_error is set, or form capture stopped with a form_url_error nothing will ask again (no
form URL left, a sign-in page, a site outside the extension's list, a form with no field).
A failure safe to repeat that needs nothing from the candidate is retried once per
application and stage, ever, once it is MIN_AGE old: an agent's error in Drafting, in
Filling's plan or in Review, or a fill the extension failed with no_screenshot, not_loaded or
not_filled. Any other failure, or one after that retry, is marked blocked at once, with the
step the candidate takes. Each retry and each mark is a row of supervisions, which the Trace
shows; a mark shows on Applications while its error stays. An application that moves is never
touched: a retry is taken only if the application still holds the error, in the same
state, in the transaction that clears it, and Drafting's retry under Drafting's lock. The
supervisor never sends nor authorizes a send (ADR 0003).
"""

import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from sqlalchemy import CursorResult, Engine, select, update
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, AlreadyRunning
from applai.applications import Blocked
from applai.capture import WAITING
from applai.drafting import AGENT as DRAFTING
from applai.drafting import draft_in_background
from applai.filling import plan_in_background
from applai.models import Application, Supervision
from applai.orchestrator import ApplicationState
from applai.review_form import review_in_background
from applai.scan import Clock

log = logging.getLogger(__name__)

EVERY_S = 300.0
MIN_AGE = timedelta(minutes=2)
RETRIED, BLOCKED = "retried", "blocked"
FORM_CAPTURE, DRAFTING_STAGE, FILLING, REVIEW, SEND = (
    "form_capture", "drafting", "filling", "review", "send"
)  # fmt: skip

_S = ApplicationState
_AGENT_ERROR = re.compile(r"agent \S+ failed: ")  # applai.agents.AgentError's message
_FILL_RETRIED = ("fill_no_screenshot", "fill_not_loaded", "fill_not_filled")
_FORM_STOPPED = ("form_sign_in_needed", "form_not_allowed", "form_no_field")
_RETRIED_ERRORS = {DRAFTING_STAGE: Application.draft_error, FILLING: Application.fill_error,
                   REVIEW: Application.review_error}  # fmt: skip


@dataclass(frozen=True)
class _Failure:
    stage: str
    error: str
    retry: bool  # safe to repeat without the candidate


def _failures(a: Application) -> list[_Failure]:
    """The failed stages of an application, none once it is sent or dropped."""
    if a.state in (_S.SENT, _S.DROPPED):
        return []
    found: list[_Failure] = []
    form = a.form_url_error
    if form and form not in WAITING and (a.form_url is None or form in _FORM_STOPPED):
        found.append(_Failure(FORM_CAPTURE, form, False))
    if a.draft_error:
        retry = a.state == _S.FORM_CAPTURED and _AGENT_ERROR.match(a.draft_error) is not None
        found.append(_Failure(DRAFTING_STAGE, a.draft_error, retry))
    if a.fill_error:
        safe = a.fill_error in _FILL_RETRIED or _AGENT_ERROR.match(a.fill_error) is not None
        found.append(_Failure(FILLING, a.fill_error, a.state == _S.ANSWERS_CHECKED and safe))
    if a.review_error:
        waiting = a.state == _S.FILLED or (a.state == _S.REVIEWED and a.review_problems is None)
        retry = waiting and _AGENT_ERROR.match(a.review_error) is not None
        found.append(_Failure(REVIEW, a.review_error, retry))
    if a.send_error:
        found.append(_Failure(SEND, a.send_error, False))
    return found


def _step(failure: _Failure) -> str:
    """What the candidate does about a blocked stage, a code the page words."""
    if failure.stage == SEND:
        return "send_by_hand"
    if "sign_in_needed" in failure.error:
        return "sign_in"
    if "not_allowed" in failure.error:
        return "check_extension"
    return "paste_form_url" if failure.stage == FORM_CAPTURE else "retry"


def _acts(session: Session, user_id: int | None = None) -> dict[tuple[int, str], list[Supervision]]:
    query = select(Supervision).order_by(Supervision.id)
    if user_id is not None:
        query = query.where(Supervision.user_id == user_id)
    acts: dict[tuple[int, str], list[Supervision]] = {}
    for act in session.scalars(query):
        acts.setdefault((act.application_id, act.stage), []).append(act)
    return acts


def _marked(acts: list[Supervision], failure: _Failure) -> bool:
    return bool(acts) and acts[-1].action == BLOCKED and acts[-1].error == failure.error


def blocked(session: Session, user_id: int) -> dict[int, Blocked]:
    """The applications marked blocked whose error is still there, by id: the first stage."""
    acts = _acts(session, user_id)
    applications = session.scalars(select(Application).where(Application.user_id == user_id))
    found: dict[int, Blocked] = {}
    for application in applications:
        for failure in _failures(application):
            if _marked(acts.get((application.id, failure.stage), []), failure):
                found.setdefault(application.id, Blocked(stage=failure.stage,
                                 error=failure.error, step=_step(failure)))  # fmt: skip
    return found


def tick(engine: Engine, data_dir: Path, runner: AgentRunner, clock: Clock) -> None:
    """Mark blocked what must be, then run each retry due, one after the other."""
    now = clock().astimezone(UTC).replace(tzinfo=None)
    due: list[tuple[int, _Failure]] = []
    with Session(engine) as session, session.begin():
        acts = _acts(session)
        for application in session.scalars(select(Application)):
            for failure in _failures(application):
                done = acts.get((application.id, failure.stage), [])
                if _marked(done, failure):
                    continue
                if failure.retry and not any(act.action == RETRIED for act in done):
                    # A stage's error is written last: the application's update is its time.
                    if now - application.updated_at >= MIN_AGE:
                        due.append((application.id, failure))
                    continue
                session.add(Supervision(user_id=application.user_id,
                            application_id=application.id, stage=failure.stage, action=BLOCKED,
                            error=failure.error, step=_step(failure), at=now))  # fmt: skip
    for application_id, failure in due:
        _retry(engine, data_dir, runner, application_id, failure, now, clock)


def _retry(
    engine: Engine,
    data_dir: Path,
    runner: AgentRunner,
    application_id: int,
    failure: _Failure,
    now: datetime,
    clock: Clock,
) -> None:
    if failure.stage == DRAFTING_STAGE:
        try:
            lock = runner.lock(DRAFTING, application_id=application_id)
        except AlreadyRunning:  # the candidate's retry runs
            return
        if not _take_retry(engine, application_id, failure, now, (_S.FORM_CAPTURED,),
                      {"draft_error": None}):  # fmt: skip
            lock.release()
            return
        draft_in_background(engine, data_dir, runner, application_id, lock)
    elif failure.stage == FILLING:
        clear = {"fill_error": None, "fill_failed_at": None}  # as Retry does
        if _take_retry(engine, application_id, failure, now, (_S.ANSWERS_CHECKED,), clear):
            plan_in_background(engine, data_dir, runner, application_id, clock)
    elif _take_retry(engine, application_id, failure, now, (_S.FILLED, _S.REVIEWED),
                {"review_error": None}):  # fmt: skip
        review_in_background(engine, data_dir, runner, application_id)


def _take_retry(
    engine: Engine,
    application_id: int,
    failure: _Failure,
    now: datetime,
    states: tuple[str, ...],
    clear: dict[str, Any],
) -> bool:
    """Clear the error and record the retry, only if the application still holds the error in
    one of states: else the candidate acted first, and nothing is written."""
    column = _RETRIED_ERRORS[failure.stage]
    with Session(engine) as session, session.begin():
        result = session.execute(
            update(Application)
            .where(
                Application.id == application_id,
                Application.state.in_(states),
                column == failure.error,
            )
            .values(**clear)
        )
        if cast(CursorResult[Any], result).rowcount != 1:
            return False
        user_id = session.get_one(Application, application_id).user_id
        session.add(Supervision(user_id=user_id, application_id=application_id,
                                stage=failure.stage, action=RETRIED, error=failure.error,
                                at=now))  # fmt: skip
    return True


class Schedule:
    """Runs tick every EVERY_S seconds in a thread of its own, until stop()."""

    def __init__(self, tick: Callable[[], None]) -> None:
        self._tick, self._stop = tick, threading.Event()
        self._thread = threading.Thread(target=self._keep, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    def _keep(self) -> None:
        while not self._stop.wait(EVERY_S):
            # A tick that fails, a busy database, is logged for the owner and done again at
            # the next; a retry's own failure is kept on its application by its stage.
            try:
                self._tick()
            except Exception:
                log.exception("supervisor tick failed; it runs again in %s s", EVERY_S)
