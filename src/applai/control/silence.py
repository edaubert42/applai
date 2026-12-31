"""Sources whose alert mails stopped: they sent them regularly and have gone silent.

The silence is counted up to the last good read of the mailbox, not up to now: a computer
switched off or an expired sign-in is no source's silence.
"""

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from applai.models import AlertStop, MailRead, Scan
from applai.watch.alerts import SOURCES
from applai.watch.mail import ALERT

REGULAR = 5  # the alerts it takes to expect another
_DAILY = {"alert_linkedin", "alert_hellowork", "alert_lesjeudis"}


def silent_sources(session: Session, user_id: int) -> dict[str, datetime]:
    """Each silent source the candidate has not stopped, with when its last alert came."""
    scans = select(Scan.finished_at, Scan.errors).where(
        Scan.user_id == user_id, Scan.finished_at.is_not(None)
    )
    read_until = next(
        (
            at
            for at, errors in session.execute(scans.order_by(Scan.finished_at.desc()))
            if at and not any(error.startswith("Outlook ") for error in errors)
        ),
        None,
    )
    if not read_until:
        return {}
    stats = {
        sender: (count, last)
        for sender, count, last in session.execute(
            select(MailRead.sender, func.count(), func.max(MailRead.received_at))
            .where(
                MailRead.user_id == user_id,
                MailRead.kind == ALERT,
                MailRead.sender.in_(SOURCES),
            )
            .group_by(MailRead.sender)
        )
    }
    stopped_by_source = dict(
        session.execute(
            select(AlertStop.source, func.max(AlertStop.last_alert_at))
            .where(AlertStop.user_id == user_id)
            .group_by(AlertStop.source)
        ).all()
    )
    silent: dict[str, datetime] = {}
    for sender, source in SOURCES.items():
        count, last = stats.get(sender, (0, None))
        limit = timedelta(days=4 if source in _DAILY else 14)
        if count < REGULAR or last is None or read_until - last <= limit:
            continue
        stopped = stopped_by_source.get(source)
        # The page was given the date to the second.
        if not stopped or last.replace(microsecond=0) > stopped:
            silent[source] = last
    return silent


def keep_alert_stop(session: Session, user_id: int, source: str, last_alert_at: datetime) -> None:
    """Keep that the candidate stopped the source's alert, having seen its alert of
    last_alert_at: a later alert's silence still shows. Commits."""
    stop = insert(AlertStop).values(user_id=user_id, source=source, last_alert_at=last_alert_at)
    session.execute(stop.on_conflict_do_nothing())
    session.commit()
