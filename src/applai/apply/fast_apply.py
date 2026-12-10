"""Fast apply (« Candidature express », ADR 0012): applAI passes the gates of one application
whose send the candidate authorized in advance, while it is clean.

Drafting calls pass_answers_gate on reaching drafted (a later page's gate too), Review
pass_form_gate on reaching reviewed, in the transaction that moves the application there. A
clean application passes with actor fast_apply and no label, counted in no correction rate
(ADR 0004); the extension then sends it as any other (ADR 0003). At the first problem it waits
at its gate, its fast_apply_stopped code saying why, and fast apply ends: every later gate is
the candidate's. A fill again ends it too. Functions write in the caller's session only.
"""

from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, select, update
from sqlalchemy.orm import Session

from applai.control.supervisor import BLOCKED, HANDED_OVER
from applai.form.review_form import merged_fields, missing_required
from applai.models import Application, CvChange, DraftAnswer, Supervision
from applai.orchestrator import Actor, ApplicationState, move
from applai.profile import Profile
from applai.texts.correct import check_answers, judge_warnings
from applai.texts.drafting import AnswerStatus

FILL_AGAIN = "fill_again"
_CHECKABLE = (AnswerStatus.PENDING, AnswerStatus.ACCEPTED, AnswerStatus.EDITED)


def _running(application: Application) -> bool:
    return application.fast_apply_at is not None and application.fast_apply_stopped is None


def stop(application: Application, code: str) -> None:
    """End fast apply on an application it runs on, saying why with code."""
    if _running(application):
        application.fast_apply_stopped = code


def _problem(
    session: Session, application: Application, profile: Profile, form: bool
) -> str | None:
    """The first problem that keeps the application from being clean, as its stop code, or
    None; form adds the checks of a filled and reviewed form."""
    query = select(DraftAnswer).where(DraftAnswer.application_id == application.id)
    answers = list(session.scalars(query))
    if any(answer.status not in _CHECKABLE for answer in answers):  # missing, rejected, cleared
        return "answer_missing"
    if any(judge_warnings(answer.judge_issues) for answer in answers):
        return "judge_warning"
    if profile.cv_sources is not None and application.cv_photo not in ("with", "without"):
        return "cv_photo"  # a fixed CV, with no CV sources, has no photo to decide
    if form:
        app = application
        fields = merged_fields(app.fields_to_fill, app.filled_fields, app.fill_plan)
        if app.cv_warning is not None:
            return "cv_warning"
        if missing_required(fields, app.fill_choices):  # empty, left blank, or not attached
            return "required_empty"
        if any(field["required"] for field in app.unread_fields or []):  # a page not read
            return "required_empty"
        if app.review_problems != []:  # of any severity
            return "review_problem"
    errors = (application.form_url_error, application.draft_error, application.fill_error,
              application.review_error, application.send_error)  # fmt: skip
    if any(errors):
        return "stage_error"
    handed = select(Supervision.id).where(
        Supervision.application_id == application.id,
        Supervision.action.in_([BLOCKED, HANDED_OVER]),
    )
    if session.scalar(handed.limit(1)) is not None:
        return "handed_over"
    return None


def pass_answers_gate(session: Session, application: Application, profile: Profile) -> bool:
    """Close a drafted application's answers gate while fast apply runs on it and it is clean,
    accepting its pending answers and CV changes; else record why fast apply stopped. Whether
    the gate was passed."""
    if not _running(application):
        return False
    if code := _problem(session, application, profile, form=False):
        application.fast_apply_stopped = code
        return False
    answers = select(DraftAnswer).where(DraftAnswer.application_id == application.id)
    changes = select(CvChange).where(CvChange.application_id == application.id)
    for row in [*session.scalars(answers), *session.scalars(changes)]:
        if row.status == AnswerStatus.PENDING:
            row.status = AnswerStatus.ACCEPTED
    check_answers(session, application.user_id, application.id, Actor.FAST_APPLY)
    return True


def pass_form_gate(
    session: Session, application: Application, profile: Profile, now: datetime
) -> None:
    """Record a reviewed application's form check, final validation and send authorization,
    authorized at now (UTC, no time zone), while fast apply runs on it and it is clean; else
    record why fast apply stopped."""
    if not _running(application):
        return
    if code := _problem(session, application, profile, form=True):
        application.fast_apply_stopped = code
        return
    # One conditional UPDATE: a turn-off (DELETE /fast-apply) committed since the read wins.
    authorized = session.execute(
        update(Application)
        .where(Application.id == application.id, Application.fast_apply_at.is_not(None),
               Application.fast_apply_stopped.is_(None))
        .values(send_authorized_at=now, send_error=None),
        execution_options={"synchronize_session": False},
    )  # fmt: skip
    if cast(CursorResult[Any], authorized).rowcount != 1:
        session.refresh(application)
        return
    application.send_authorized_at, application.send_error = now, None
    move(session, application, ApplicationState.FORM_CHECKED, Actor.FAST_APPLY)
    move(session, application, ApplicationState.VALIDATED, Actor.FAST_APPLY)
