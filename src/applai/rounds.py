"""The interview rounds of an application, and where they say its hiring process stands.

The candidate writes each one (applai.api.applications), and a mail fills what they did not type
(applai.watch.match.meeting). Where the process stands is computed at each read and never stored: a
planned round whose time has passed stays planned until the candidate says it is done or cancelled,
or a mail cancels it. A refusal or an archive keeps the rounds, and the process stands nowhere
until its undo.
The functions that write do it in the caller's session, under the database's write lock.
"""

from datetime import UTC, date, datetime, timedelta
from itertools import groupby
from typing import Any, Literal, NamedTuple, Self
from urllib.parse import urlsplit

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.models import Application, InterviewRound
from applai.models.base import utc
from applai.orchestrator import ApplicationState

Kind = Literal["first_call", "team", "technical", "exercise", "final", "other"]
Status = Literal["planned", "done", "cancelled"]
Process = Literal["upcoming", "to_schedule", "to_record", "waiting"]
LENGTH = timedelta(hours=1)  # of a round whose end is unknown
MAILED = ("kind", "starts_at", "ends_at", "person", "link")  # the values a mail may give


def check_link(link: str) -> None:
    """Raise ValueError for a link that is not http(s)."""
    parts = urlsplit(link)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("a round's link starts with http:// or https://")


class Written(BaseModel):
    """A round as the candidate writes it, whole: a value left out is refused, not cleared."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: Kind
    starts_at: AwareDatetime | None
    ends_at: AwareDatetime | None
    person: str | None = Field(max_length=200)
    link: str | None = Field(max_length=2000)
    status: Status

    @field_validator("starts_at", "ends_at")
    @classmethod
    def _in_range(cls, moment: datetime | None) -> datetime | None:
        try:
            _ = moment and utc(moment)
        except OverflowError:
            raise ValueError("a round's date is out of range") from None
        return moment

    @field_validator("link")
    @classmethod
    def _http(cls, link: str | None) -> str | None:
        if link is not None:
            check_link(link)
        return link

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        if self.starts_at and self.ends_at and self.ends_at < self.starts_at:
            raise ValueError("a round ends after its start")
        return self


class Listed(BaseModel):
    """A round as the page shows it. position: its rank, from 1, among those not cancelled, none
    for a cancelled one. Dates are in UTC."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    position: int | None
    kind: Kind
    starts_at: datetime | None
    ends_at: datetime | None
    person: str | None
    link: str | None
    status: Status
    prep_sheet: dict[str, Any] | None  # applai.texts.prep_sheet.stored
    prep_error: str | None  # why the last one asked for is not there
    preparing: bool = False  # set by applai.api.applications, which alone knows the runs
    debrief: dict[str, Any] | None  # applai.training.debrief.save

    @field_serializer("starts_at", "ends_at")
    def _utc(self, value: datetime | None) -> str | None:
        return None if value is None else value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Standing(NamedTuple):
    """Where the process of an application stands, the current round's rank among those not
    cancelled, how many those are, every round, and the day the company gave for its answer once it
    has passed without a next round. process is none once refused or archived."""

    process: Process | None
    round_position: int | None
    round_count: int
    rounds: list[Listed]
    answer_late: date | None


def mailed_only(round: InterviewRound) -> bool:
    """Whether a mail made the round and the candidate typed none of it, nor marked it done or
    wrote its debrief."""
    written = {name for name in MAILED if getattr(round, name) is not None}
    untouched = round.status != "done" and round.debrief is None
    return untouched and written <= set(round.from_mail)


def of(session: Session, application_id: int) -> list[InterviewRound]:
    """The application's rounds, in order."""
    mine = InterviewRound.application_id == application_id
    return list(
        session.scalars(select(InterviewRound).where(mine).order_by(InterviewRound.position))
    )


def listed(session: Session, application_id: int) -> list[Listed]:
    return _ranked(of(session, application_id))


def _ranked(rounds: list[InterviewRound]) -> list[Listed]:
    found = [Listed.model_validate(round) for round in rounds]
    rank = 0
    for round in found:
        rank += round.status != "cancelled"
        round.position = None if round.status == "cancelled" else rank
    return found


def write(round: InterviewRound, written: Written) -> bool:
    """Replace every value of round by written's. One of a mail's that changes is the candidate's
    from then on; one the page only sends back stays the mail's. Whether its prep sheet starts by
    itself then: it becomes planned, and none was ever asked for."""
    starts = written.status == "planned" != round.status
    before = {name: getattr(round, name) for name in MAILED}
    starts_at = written.starts_at and utc(written.starts_at)
    starts_on = round.starts_on if starts_at is None else None
    note_move(round, starts_at, starts_on)
    round.kind, round.status = written.kind, written.status
    round.person, round.link = written.person or None, written.link
    round.starts_at, round.starts_on = starts_at, starts_on
    round.ends_at = written.ends_at and utc(written.ends_at)
    round.from_mail = [name for name in round.from_mail if getattr(round, name) == before[name]]
    return starts and round.prep_sheet is None and round.prep_error is None


def note_move(round: InterviewRound, starts_at: datetime | None, starts_on: date | None) -> None:
    """Keep the date round leaves for this one, not written yet. A day that gains its time is no
    move: the date it left before stays."""
    day = start_day(round)
    if day is None or (starts_at, starts_on) == (round.starts_at, round.starts_on):
        return
    if round.starts_at is not None or starts_at is None or day_of(starts_at) != day:
        round.was_on, round.was_at = day, round.starts_at


def change(round: InterviewRound, changes: dict[str, object]) -> bool:
    """Replace only the values changes names; the round they give is checked whole. As write."""
    kept = Listed.model_validate(round).model_dump(include=set(Written.model_fields))
    return write(round, Written.model_validate(kept | changes))


def add(session: Session, application: Application, written: Written) -> InterviewRound:
    """Add a round after the application's last one, and give it its id."""
    position = max((round.position for round in of(session, application.id)), default=0) + 1
    round = InterviewRound(
        user_id=application.user_id,
        application_id=application.id,
        position=position,
        from_mail=[],
    )
    write(round, written)
    session.add(round)
    session.flush()
    return round


def standings(session: Session, user_id: int, now: datetime) -> dict[int, Standing]:
    """Where the process of each application with a round stands at now, in UTC, by id."""
    going = (Application.state == ApplicationState.SENT) & Application.archived_at.is_(None)
    found = session.execute(
        select(InterviewRound, going)
        .join(Application, Application.id == InterviewRound.application_id)
        .where(InterviewRound.user_id == user_id)
        .order_by(InterviewRound.application_id, InterviewRound.position)
    )
    stand: dict[int, Standing] = {}
    for application_id, rows in groupby(found, key=lambda row: row[0].application_id):
        pairs = [(round, moving) for round, moving in rows]
        kept = [round for round, _ in pairs if round.status != "cancelled"]
        # The first planned one, else the last one done.
        current = next((r for r in kept if r.status == "planned"), kept[-1] if kept else None)
        process = _process(current, now) if pairs[0][1] else None
        position = kept.index(current) + 1 if current else None
        rounds = _ranked([round for round, _ in pairs])
        late = _answer_late(current, now) if current and process == "waiting" else None
        stand[application_id] = Standing(process, position, len(kept), rounds, late)
    return stand


def _answer_late(current: InterviewRound, now: datetime) -> date | None:
    """The day the company gave for its answer about the round, once it has passed at now."""
    following: dict[str, Any] | None = current.debrief and current.debrief["next"]
    given: str | None = following.get("answer_on") if following else None
    day = date.fromisoformat(given) if given else None
    return day if day and day < day_of(now) else None


def _process(current: InterviewRound | None, now: datetime) -> Process:
    if current is None or current.status != "planned":
        return "waiting"
    if current.starts_at is None and current.ends_at is None:
        return "to_schedule"
    return "to_record" if over(current, now) else "upcoming"


def day_of(at: datetime) -> date:
    """The candidate's day at that time, in UTC."""
    try:
        return at.replace(tzinfo=UTC).astimezone().date()
    except (ValueError, OverflowError, OSError):  # the candidate typed the last day of year 9999
        return at.date()


def start_day(round: InterviewRound) -> date | None:
    """The candidate's day the round starts on, none when neither a time nor a day is known."""
    return day_of(round.starts_at) if round.starts_at else round.starts_on


def over(round: InterviewRound, now: datetime) -> bool:
    """Whether the round's time has passed at now, in UTC."""
    if round.ends_at is not None:
        return round.ends_at <= now
    return round.starts_at is not None and round.starts_at <= now - LENGTH
