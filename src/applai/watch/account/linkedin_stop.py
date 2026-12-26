"""The stops LinkedIn's warnings put on the candidate's account, as kept in linkedin_stops."""

from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from applai.models import LinkedInSearch, LinkedInStop, Offer

WARNINGS = {  # the server's codes that stop every use of the account, and applAI's for each
    "rate_limited": "linkedin_rate_limited",
    "account_restricted": "linkedin_account_restricted",
    "auth_required": "linkedin_auth_required",  # a captcha or a check of identity too
}


def current_stop(session: Session, user_id: int) -> LinkedInStop | None:
    """The last warning the candidate has not resumed after; none: the account may be used."""
    return session.scalar(
        select(LinkedInStop)
        .where(LinkedInStop.user_id == user_id, LinkedInStop.resumed_at.is_(None))
        .order_by(LinkedInStop.id.desc())
        .limit(1)
    )


def keep_stop(session: Session, user_id: int, code: str, now: datetime) -> None:
    """Add the stop, beside one another run may have kept meanwhile, and commit it at once."""
    session.add(LinkedInStop(user_id=user_id, code=code, stopped_at=now))
    session.commit()


def end_stop(session: Session, user_id: int, stop_id: int, now: datetime) -> None:
    """End the stop the candidate saw and those before it; a later one, unseen, still holds.
    Once none holds, the offers and searches lose the errors that say to resume. Calls nothing;
    commits."""
    session.execute(
        update(LinkedInStop)
        .where(LinkedInStop.user_id == user_id, LinkedInStop.id <= stop_id)
        .where(LinkedInStop.resumed_at.is_(None))
        .values(resumed_at=now)
    )
    if current_stop(session, user_id) is None:
        session.execute(
            update(Offer)
            .where(Offer.user_id == user_id, Offer.detail_error.in_(WARNINGS.values()))
            .values(detail_error=None, detail_failed_at=None)
        )
        session.execute(
            update(Offer)
            .where(Offer.user_id == user_id, Offer.reread_error.in_(WARNINGS.values()))
            .values(reread_error=None, reread_failed_at=None)
        )
        stopped = LinkedInSearch.account_error.in_(WARNINGS.values())
        session.execute(
            update(LinkedInSearch)
            .where(LinkedInSearch.user_id == user_id, stopped)
            .values(account_error=None)
        )
    session.commit()


def without_ended(session: Session, user_id: int, errors: list[str]) -> list[str]:
    """errors, less the stop codes once no stop holds: their sentences say to resume."""
    if current_stop(session, user_id):
        return errors
    return [error for error in errors if error not in WARNINGS.values()]


def resumed_since(session: Session, user_id: int, since: datetime) -> bool:
    """Whether the candidate ended a stop at since or later."""
    ended = select(LinkedInStop.id).where(
        LinkedInStop.user_id == user_id, LinkedInStop.resumed_at >= since
    )
    return session.scalar(ended.limit(1)) is not None
