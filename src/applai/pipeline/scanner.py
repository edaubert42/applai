"""When a scan runs (ADR 0018).

Scanner runs one scan at a time (applai.pipeline.scan.run_scan, handed to it): at each of
scan_times while applai serve runs, at startup when the last slot has no scan, and by hand, refused
for COOLDOWN after a scan without errors unless forced, or LinkedIn's stop ended since it started.
Every time comes from its clock: tests move the clock instead of waiting.
"""

import math
import threading
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, time, timedelta

from pydantic import BaseModel, Field
from sqlalchemy import Engine, case, func, select
from sqlalchemy.orm import Session

from applai.models import LOCAL_USER_ID, Offer, OfferOrigin, Scan
from applai.pipeline.scan import Found, scan_plain
from applai.watch.account.linkedin_stop import resumed_since, without_ended
from applai.watch.linkedin import MAX_READS_PER_DAY, Progress, reads_today
from applai.watch.scan import SCAN_ERRORS_LOCK, Clock, ServiceReport, local_now, utc

SCAN_TIMES = ("10:30", "17:30")  # the candidate's local time
COOLDOWN = timedelta(minutes=30)
CHECK_EVERY_S = 300.0  # after the machine slept, a missed slot runs this late at most


class ScanRefused(Exception):
    """A scan that cannot start now; seconds_left says when one can, when time is the reason."""

    def __init__(self, message: str, seconds_left: int | None = None) -> None:
        super().__init__(message)
        self.seconds_left = seconds_left


class LastScan(BaseModel):
    started_at: datetime
    finished_at: datetime | None  # none: running, or applAI stopped during it
    by_hand: bool
    new_offers: int
    errors: list[str]


class LinkedInReadProgress(BaseModel):
    read: int  # the LinkedIn offers the running scan went through, read or failed
    total: int  # the new LinkedIn offers it had to read


class ScanStatus(BaseModel):
    running: bool
    stopping: bool = False
    active_service: str | None = None
    services_used: list[str] = Field(default_factory=list)
    last_scan: LastScan | None
    next_slot: datetime | None
    manual_scan_in_s: int | None  # seconds before a scan by hand is allowed; none: now
    linkedin_reads_today: int
    linkedin_reads_per_day: int
    linkedin_progress: LinkedInReadProgress | None  # none: no scan is reading LinkedIn
    last_24h: dict[str, int]  # the offers created in the last 24 hours, by source; by hand: manual


class Scanner:
    """Runs scan, one at a time, at the slots of scan_times and by hand; records each in scans.

    scan is given callbacks for LinkedIn progress and active services, plus a cancel event.
    """

    def __init__(
        self,
        engine: Engine,
        scan: Callable[[Progress, ServiceReport, threading.Event], Found],
        clock: Clock = local_now,
        scan_times: Sequence[str] = SCAN_TIMES,
        user_id: int = LOCAL_USER_ID,
    ) -> None:
        self._engine, self._scan, self._clock, self._user_id = engine, scan, clock, user_id
        self._times = [time.fromisoformat(slot) for slot in scan_times]
        self._running = threading.Lock()  # held from a scan's start to its end
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._cancel = threading.Event()
        self._schedule: threading.Thread | None = None
        self._linkedin: LinkedInReadProgress | None = None  # replaced whole: read by other threads
        self._active_service: str | None = None
        self._services_used: tuple[str, ...] = ()

    def start(self, by_hand: bool = True, force: bool = False) -> int:
        """Start a scan in the background and return its id, or raise ScanRefused; force: past
        the cooldown, to test a change."""
        if not self._running.acquire(blocking=False):
            raise ScanRefused("A scan is running.")
        try:
            now = utc(self._clock())
            with Session(self._engine) as session:
                if by_hand and not force:
                    _refuse_if_too_soon(session, self._last(session), now)
                scan = Scan(user_id=self._user_id, by_hand=by_hand, started_at=now)
                session.add(scan)
                session.commit()
                scan_id = scan.id
        except BaseException:
            self._running.release()
            raise
        self._cancel.clear()
        self._active_service = None
        self._services_used = ()
        self._thread = threading.Thread(target=self._run, args=(scan_id,), daemon=True)
        self._thread.start()
        return scan_id

    def request_stop(self) -> bool:
        """Ask the running scan to stop cleanly; return False when no scan is running."""
        if not self._running.locked():
            return False
        self._cancel.set()
        return True

    def tick(self) -> int | None:
        """Start the scan of the last slot if it has none; return its id."""
        slot = max(self._slots(self._clock(), before=True), default=None)
        if slot is None:
            return None
        with Session(self._engine) as session:
            done = session.scalar(select(Scan.id).where(  # a scan cut off by a stop did not
                Scan.user_id == self._user_id, Scan.started_at >= utc(slot),
                Scan.finished_at.is_not(None),
            ).limit(1))  # fmt: skip
        if done is not None:
            return None
        try:
            return self.start(by_hand=False)
        except ScanRefused:  # one is running; the next tick sees whether it covered the slot
            return None

    def wait(self, timeout: float | None = None) -> None:
        """Wait for the scan running, if any, to end."""
        if self._thread:
            self._thread.join(timeout)

    def start_schedule(self) -> None:
        """Scan now if the last slot was missed, then at each slot until stop_schedule()."""
        self.tick()
        self._schedule = threading.Thread(target=self._keep_schedule, daemon=True)
        self._schedule.start()

    def stop_schedule(self) -> None:
        """Stop the schedule and wake any sleeping scan."""
        self._stop.set()
        self._cancel.set()
        if self._schedule:
            self._schedule.join()

    def status(self) -> ScanStatus:
        with Session(self._engine) as session:
            running = self._running.locked()  # first: a scan ends after its row is committed
            last = self._last(session)
            return ScanStatus(
                running=running,
                stopping=running and self._cancel.is_set(),
                active_service=self._active_service if running else None,
                services_used=list(self._services_used) if running else [],
                last_scan=None if last is None else LastScan(
                    started_at=last.started_at.replace(tzinfo=UTC),
                    finished_at=last.finished_at.replace(tzinfo=UTC) if last.finished_at else None,
                    by_hand=last.by_hand, new_offers=last.new_offers, errors=last.errors,
                ),
                next_slot=min(self._slots(self._clock(), before=False), default=None),
                manual_scan_in_s=_cooldown_left(session, last, utc(self._clock())),
                linkedin_reads_today=reads_today(session, utc(self._clock()), self._user_id),
                linkedin_reads_per_day=MAX_READS_PER_DAY,
                linkedin_progress=self._linkedin,
                last_24h=_created_since(session, utc(self._clock()), self._user_id),
            )  # fmt: skip

    def _keep_schedule(self) -> None:
        while not self._stop.wait(self._seconds_to_next_check()):
            self.tick()

    def _seconds_to_next_check(self) -> float:
        now = self._clock()
        slot = min(self._slots(now, before=False), default=None)
        until = (slot - now).total_seconds() if slot else CHECK_EVERY_S
        return max(0.0, min(until, CHECK_EVERY_S))

    def _slots(self, now: datetime, before: bool) -> Iterator[datetime]:
        """The slots of yesterday, today and tomorrow up to now, or after it."""
        for days in (-1, 0, 1):
            day = now.date() + timedelta(days=days)
            for at in self._times:
                # local_now()'s offset is today's: across a change of summer time, yesterday's
                # and tomorrow's slots are an hour off, which only delays or advances one scan.
                slot = datetime.combine(day, at, tzinfo=now.tzinfo)
                if (slot <= now) == before:
                    yield slot

    def _last(self, session: Session) -> Scan | None:
        latest = Scan.started_at.desc(), Scan.id.desc()
        return session.scalar(
            select(Scan).where(Scan.user_id == self._user_id).order_by(*latest).limit(1)
        )

    def _run(self, scan_id: int) -> None:
        try:
            try:
                found = self._scan(self._report_linkedin, self._report_service, self._cancel)
            except Exception as error:
                found = Found(errors=[f"The scan stopped: {scan_plain(error)}."])
            with SCAN_ERRORS_LOCK, Session(self._engine) as session:
                scan = session.get_one(Scan, scan_id)
                scan.finished_at = utc(self._clock())
                scan.new_offers = found.new_offers  # and the errors written meanwhile stay
                # The extension's readers may have written the same line: kept once.
                errors = list(dict.fromkeys([*scan.errors, *found.errors]))
                scan.errors = without_ended(session, self._user_id, errors)
                session.commit()
        finally:
            self._linkedin = None
            self._active_service = None
            self._services_used = ()
            self._cancel.clear()
            self._running.release()

    def _report_linkedin(self, read: int, total: int) -> None:
        self._linkedin = LinkedInReadProgress(read=read, total=total)

    def _report_service(self, service: str) -> None:
        self._active_service = service
        if service not in self._services_used:
            self._services_used = (*self._services_used, service)


def _cooldown_left(session: Session, last: Scan | None, now: datetime) -> int | None:
    """The seconds before a scan by hand is allowed, as the database keeps times; none: now."""
    if last is None or last.finished_at is None or last.errors:
        return None
    if resumed_since(session, last.user_id, last.started_at):  # it may have left LinkedIn unread
        return None
    left = COOLDOWN - (now - last.finished_at)
    return math.ceil(left.total_seconds()) if left > timedelta(0) else None


def _refuse_if_too_soon(session: Session, last: Scan | None, now: datetime) -> None:
    seconds_left = _cooldown_left(session, last, now)
    if seconds_left is not None:
        ago = (int(COOLDOWN.total_seconds()) - seconds_left) // 60
        raise ScanRefused(
            f"The last scan ended {ago} minutes ago, without errors: the next one can start"
            f" in {math.ceil(seconds_left / 60)} minutes.",
            seconds_left=seconds_left,
        )


def _created_since(session: Session, now: datetime, user_id: int) -> dict[str, int]:
    """The candidate's offers created in the 24 hours before now, by source; by hand: manual."""
    name = case((Offer.origin == OfferOrigin.MANUAL, "manual"), else_=Offer.source)
    counts = session.execute(
        select(name, func.count())
        .where(Offer.user_id == user_id, Offer.created_at >= now - timedelta(hours=24))
        .where(name.is_not(None))
        .group_by(name)
    )
    return {source: count for source, count in counts}
