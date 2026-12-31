"""The check for a company contact when fast apply runs on the application, Review, then what
follows it: fast apply's form gate, in the transaction that moves the application to reviewed
(ADR 0012), and Drafting, for a later page that joined the form."""

from contextlib import suppress
from datetime import datetime
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentRunner
from applai.apply import fast_apply
from applai.form import review_form as review
from applai.form.review.problems import ReviewProblem
from applai.models import Application
from applai.offers import company_contact
from applai.pipeline.drafting import draft_in_background
from applai.profile import Profile, ProfileError, load_profile
from applai.watch.scan import Clock, Watch


def review_form(
    runner: AgentRunner,
    database: Engine,
    data_dir: Path,
    application_id: int,
    profile: Profile,
    clock: Clock,
    watch: Watch | None = None,
) -> list[ReviewProblem]:
    """applai.form.review_form.review_form handed fast apply's form gate, and Drafting for a
    later page that joined the form. Before it, when fast apply runs on the application, the
    candidate's mailbox is checked for a company contact with watch; without watch it is not
    checked, and the gate stops fast apply."""
    contact: company_contact.Checked = "not_checked"
    with Session(database) as session:
        checks = fast_apply.passes_form_gate(session.get_one(Application, application_id))
    if checks and watch is not None:
        contact = company_contact.check(database, data_dir, watch, application_id, clock)

    def gate(session: Session, application: Application, now: datetime) -> None:
        fast_apply.pass_form_gate(session, application, profile, now, contact)

    return review.review_form(
        runner, database, data_dir, application_id, profile, clock, draft_in_background, gate
    )


def review_in_background(
    database: Engine,
    data_dir: Path,
    runner: AgentRunner,
    application_id: int,
    clock: Clock,
    watch: Watch | None = None,
) -> None:
    """Run Review in the background; any error stays on the application for manual retry. The app
    hands watch to each start of a Review (applai.app)."""
    try:
        profile = load_profile(data_dir)
    except ProfileError as error:
        review.record_failure(database, application_id, str(error))
        return
    with suppress(Exception):
        review_form(runner, database, data_dir, application_id, profile, clock, watch)
