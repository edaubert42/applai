"""Drafting, then what follows it: copilot's, then fast apply's answers gate, in the transaction
that moves the application to drafted (ADR 0012, 0014), and, when a gate passed, the fill
planned after it, as the candidate's answers gate does (applai.api.texts)."""

from contextlib import nullcontext, suppress
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentRunner
from applai.apply import copilot, fast_apply
from applai.form.filling import plan_in_background
from applai.models import Application, DraftAnswer
from applai.pipeline import cv_tailoring
from applai.profile import Profile, ProfileError, load_profile
from applai.run_lock import RunLock
from applai.texts import drafting
from applai.watch.scan import local_now


def draft_application(
    runner: AgentRunner,
    database: Engine,
    application_id: int,
    profile: Profile,
    data_dir: Path | None = None,
    lock: RunLock | None = None,
) -> list[DraftAnswer]:
    """applai.texts.drafting.draft_application handed the answers gates; with the data
    directory, the fill is planned once a gate passed and the CV tailoring copilot started at
    the click ended."""
    passed = False

    def gates(session: Session, application: Application) -> None:
        nonlocal passed
        passed = copilot.pass_answers_gate(session, application) or fast_apply.pass_answers_gate(
            session, application, profile
        )

    rows = drafting.draft_application(runner, database, application_id, profile, data_dir, lock,
                                      gates)  # fmt: skip
    if passed and data_dir is not None:
        cv_tailoring.wait(runner, application_id)  # copilot's, started at the click
        plan_in_background(database, data_dir, runner, application_id, local_now)
    return rows


def draft_in_background(
    database: Engine,
    data_dir: Path,
    runner: AgentRunner,
    application_id: int,
    lock: RunLock | None = None,
) -> None:
    """Draft the application; a failure stays on it as its draft_error, for a retry.

    lock, the caller's lock of Drafting on the application, is released at the end,
    however it ends; without it, an application Drafting runs on already is left to it.
    """
    with lock or nullcontext():
        try:
            profile = load_profile(data_dir)
        except ProfileError as error:  # its message holds no value of the profile
            drafting.record_failure(database, application_id, str(error))
            return
        with suppress(Exception):  # recorded by draft_application, or AlreadyRunning
            draft_application(runner, database, application_id, profile, data_dir, lock)
