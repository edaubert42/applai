"""Review, then what follows it: fast apply's form gate, in the transaction that moves the
application to reviewed (ADR 0012), and Drafting, for a letter left to a later page."""

from contextlib import suppress
from pathlib import Path

from sqlalchemy import Engine

from applai.agents import AgentRunner
from applai.apply import fast_apply
from applai.form import review_form as review
from applai.pipeline.drafting import draft_in_background
from applai.profile import Profile, ProfileError, load_profile
from applai.watch.scan import Clock


def review_form(
    runner: AgentRunner,
    database: Engine,
    data_dir: Path,
    application_id: int,
    profile: Profile,
    clock: Clock,
) -> list[review.ReviewProblem]:
    """applai.form.review_form.review_form handed fast apply's form gate, and Drafting for a
    letter left to a later page."""
    return review.review_form(
        runner,
        database,
        data_dir,
        application_id,
        profile,
        clock,
        draft_in_background,
        lambda session, application, now: fast_apply.pass_form_gate(
            session, application, profile, now
        ),
    )


def review_in_background(
    database: Engine, data_dir: Path, runner: AgentRunner, application_id: int, clock: Clock
) -> None:
    """Run Review in the background; any error stays on the application for manual retry."""
    try:
        profile = load_profile(data_dir)
    except ProfileError as error:
        review.record_failure(database, application_id, str(error))
        return
    with suppress(Exception):
        review_form(runner, database, data_dir, application_id, profile, clock)
