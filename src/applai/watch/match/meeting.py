"""The interview round a mail is about, and what the mail changes in it (applai.watch.replies).

The mail_reply agent copies what a sure invitation says of one meeting; code trusts none of it. The
link must be one of the mail's text, whole. The date must be real and, for a meeting to come, not
before the mail's own, else the mail changes no round. Code converts it to UTC from the time zone
the mail states, else this machine's, the candidate's. A date with no time, or in a zone code does
not know, leaves the round to schedule on that day (starts_on).

A mail that sets a meeting fills the round of the same start, or else the same link, whatever mail
or hand wrote it, or adds one; a done or cancelled round of that start is neither changed nor made
again. A mail that moves or cancels a meeting changes the one planned round it names by its former
date or its link, or, naming none, the only one still to come; it changes none when that leaves a
doubt. A move to the date of a round already there, which never moved, cancels the one it names by
its former date. A move already made, by an earlier mail or by hand, only fills the round it moved
(was_on, was_at); when another planned round is at the former date too, the mail's link says which
one it is about, and with no such link nothing changes. A moved meeting with no round to come gets
one. A mail writes a value only when it is empty or a mail's (from_mail): the candidate's stay, a
start of theirs with its end. One the mail does not give stays, but the date and end of a moved
meeting, which are no longer true.
"""

import re
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from typing import Any, Literal, NamedTuple
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy.orm import Session

from applai import rounds
from applai.models import Application, InterviewRound
from applai.orchestrator import ApplicationState
from applai.watch.mail import Reply

PROMPT = """\
meeting: what an "interview" mail does to one meeting of the application, else does "none".
does is "sets" when the mail gives the one date of a meeting that will take place: a confirmation, a
calendar invitation, a reminder; "moves" when it gives a meeting already arranged another date, or
postpones it; "cancels" when it cancels the meeting and gives no other date.
does is "none" for a proposal of several slots with none chosen, a question about when the candidate
is free, a page to pick a slot on, a webinar, a date that is the job's start or a deadline to
answer, a mail the candidate wrote, and any mail that is not an "interview".
Copy the values below from the mail; each is empty when the mail does not say it. Never guess one.
starts: when the meeting starts, for "cancels" the one cancelled: "YYYY-MM-DDTHH:MM", the time as
the mail writes it, never converted, or "YYYY-MM-DD" when it gives no time. A date with no year is
the first one from received_on on.
ends: when it ends, written the same way, from its end or its duration.
moved_from: for "moves", the date the meeting had before, written the same way.
time_zone: the zone the mail states for these times, as an IANA name ("Europe/Paris") or an offset
from UTC ("+01:00"); empty when the mail states none, whatever its language.
person: the name of who meets the candidate, not the candidate's.
link: the link to join the meeting, copied whole; never one to pick a slot or to unsubscribe.
"""
_TEXTS = ("starts", "ends", "moved_from", "time_zone", "person", "link")
_DOES = ["sets", "moves", "cancels", "none"]
SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["does", *_TEXTS],
    "properties": {"does": {"enum": _DOES}, **{name: {"type": "string"} for name in _TEXTS}},
}
MAX_PERSON, MAX_LINK = 200, 2000  # as the candidate's (rounds.Written)
_URL = re.compile(r"https?://[^\s<>\"'«»]+", re.IGNORECASE)
_AFTER_URL = ".,;:!?)]"  # the marks of the sentence a link ends
_OFFSET = re.compile(r"(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?")


class Meeting(BaseModel):
    """What the agent says of the meeting, unchecked."""

    does: Literal["sets", "moves", "cancels", "none"]
    starts: str
    ends: str
    moved_from: str
    time_zone: str
    person: str
    link: str


class _When(NamedTuple):
    day: date  # in the candidate's time zone
    at: datetime | None  # in UTC, as the database keeps times; none when only the day is sure


class _Said(NamedTuple):
    """The meeting's checked values, each none when the mail does not back it."""

    when: _When | None
    ends_at: datetime | None
    person: str | None
    link: str | None


def record(
    session: Session, application: Application, meeting: Meeting, mail: Reply
) -> tuple[InterviewRound | None, bool]:
    """Change the round of the application the mail is about, or add it, in the session's
    transaction; nothing when a check fails or code cannot tell which round it is. Returns the
    round that takes place as the mail says, none for a cancelled one, and whether it is added."""
    if application.state not in (ApplicationState.VALIDATED, ApplicationState.SENT):
        return None, False  # refused or dropped meanwhile: its rounds are read only
    when, before = (_when(text, meeting.time_zone) for text in (meeting.starts, meeting.moved_from))
    if (meeting.starts and when is None) or (meeting.moved_from and before is None):
        return None, False
    known, link = rounds.of(session, application.id), _link(meeting.link, mail.text)
    if meeting.does == "cancels":
        round = _named(known, when, link, mail.received_at)
        # The only one to come, but the mail names another by its link: which one is it?
        if round is not None and (when or not link or round.link in (None, link)):
            round.status = "cancelled"
        return None, False
    if meeting.does == "none" or (when is not None and _past(when, mail.received_at)):
        return None, False
    ends = _when(meeting.ends, meeting.time_zone)
    ends_at = ends.at if ends and when and when.at and ends.at and ends.at >= when.at else None
    person = " ".join(meeting.person.split())[:MAX_PERSON].strip() or None
    said = _Said(when, ends_at, person, link)
    if meeting.does == "moves":
        round, settled = _move(known, said, before, mail.received_at)
        if settled:
            return round, False
    return _set(session, application, known, said, mail.received_at)


def _move(
    known: list[InterviewRound], said: _Said, before: _When | None, received_at: datetime
) -> tuple[InterviewRound | None, bool]:
    """Apply a moved meeting to the rounds there. Returns the one it is about, if code can tell,
    and False when it is left to set, as a new one."""
    when = said.when
    if before:
        made = [round for round in known if _made(round, when, before)]
        still = [r for r in known if r.status == "planned" and _same(r, before) and r not in made]
        if made and still:  # read again, or about another meeting of that date? Its link says
            linked = [r for r in (*made, *still) if said.link and r.link == said.link]
            known = [round for round in known if round not in made]
            made = [round for round in linked if round in made]
            if bool(made) == (len(made) < len(linked)):  # neither, or both
                return None, True
        if made:
            if len(made) == 1 and made[0].status == "planned":
                _fill(made[0], said)
                return made[0], True
            return None, True
    if when and _replaced(known, said, when, before, received_at):
        return None, False
    round = _named(known, before, said.link, received_at)
    if round is not None:
        _fill(round, said, moved=True)
        if before and (before.at or when is None or when.day != before.day):  # else its time alone
            was_at = round.was_at if round.was_on == before.day else None
            round.was_on, round.was_at = before.day, before.at or was_at
        return round, True
    return None, any(_to_come(round, received_at) for round in known)  # which one is it?


def _replaced(
    known: list[InterviewRound],
    said: _Said,
    when: _When,
    before: _When | None,
    received_at: datetime,
) -> bool:
    """Whether the moved meeting has a round at its new date already; the one at its former date is
    then cancelled. A round that moved there from another date is another meeting's."""
    there = [r for r in known if r.status == "planned" and _starts(r, when)]
    if before is None:
        return bool(there)
    there = [round for round in there if round.was_on is None]
    old = _named(known, before, said.link, received_at)
    if there and old is not None and not _starts(old, when):
        old.status = "cancelled"
        for round in there:
            round.was_on, round.was_at = before.day, before.at or old.starts_at
    return bool(there)


def _set(
    session: Session,
    application: Application,
    known: list[InterviewRound],
    said: _Said,
    received_at: datetime,
) -> tuple[InterviewRound | None, bool]:
    """Fill the round of the meeting the mail sets, or add it when it has a date and no round.
    Returns it, if code can tell which, and whether it is added."""
    added = False
    linked = [round for round in known if said.link and round.link == said.link]
    same = _at(known, said.when) or [round for round in linked if _to_come(round, received_at)]
    if len(same) > 1:  # its link says which one
        same = [round for round in same if round in linked] or same
    if not same and said.when is not None:
        empty = rounds.Written(
            kind="other", starts_at=None, ends_at=None, person=None, link=None, status="planned"
        )
        same, added = [rounds.add(session, application, empty)], True
        same[0].from_mail = ["kind"]  # a round a mail made (rounds.mailed_only)
    planned = [round for round in same if round.status == "planned"]
    if len(planned) != 1:
        return None, False
    _fill(planned[0], said)
    return planned[0], added


def _named(
    known: list[InterviewRound], when: _When | None, link: str | None, received_at: datetime
) -> InterviewRound | None:
    """The one planned round of that date, or of that link with no date yet; when the mail gives no
    date, the one of that link, else the only one to come. A day alone may be any round's of that
    day, with a time or not: the link says which. None in doubt."""
    linked = [round for round in known if link and round.link == link]
    if when is None:
        found = linked or [round for round in known if _to_come(round, received_at)]
    elif found := _at(known, when):
        found = [round for round in found if round in linked] if len(found) > 1 else found
    else:
        found = [round for round in linked if round.starts_at is None and round.starts_on is None]
    planned = [round for round in found if round.status == "planned"]
    return planned[0] if len(planned) == 1 else None


def _fill(round: InterviewRound, said: _Said, moved: bool = False) -> None:
    """Write in the round what the mail says and the candidate did not type."""

    def typed(name: str) -> bool:
        return getattr(round, name) is not None and name not in round.from_mail

    values: dict[str, Any] = {
        name: value
        for name, value in (("person", said.person), ("link", said.link))
        if value is not None and not typed(name)
    }
    when = said.when
    starts_at = when.at if when else None
    # The round's date stays when the mail gives its day alone, or no date for a meeting unmoved.
    dated = moved or (when is not None and (starts_at is not None or not _same(round, when)))
    if dated and not (typed("starts_at") and starts_at != round.starts_at):
        ends_at = said.ends_at
        if typed("ends_at") or (ends_at is None and starts_at == round.starts_at):
            ends_at = round.ends_at
        if not (starts_at and ends_at and ends_at < starts_at):
            starts_on = when.day if when and starts_at is None else None
            rounds.note_move(round, starts_at, starts_on)
            values |= {"starts_at": starts_at, "ends_at": ends_at}
            round.starts_on = starts_on
    changed = {name for name, value in values.items() if value != getattr(round, name)}
    for name in changed:
        setattr(round, name, values[name])
    round.from_mail = sorted({*round.from_mail, *changed})


def _to_come(round: InterviewRound, at: datetime) -> bool:
    """Whether the planned round's time, or the day a mail gave it, had not passed at that time."""
    gone = round.starts_on < rounds.day_of(at) if round.starts_on else rounds.over(round, at)
    return round.status == "planned" and not gone


def _at(known: list[InterviewRound], when: _When | None) -> list[InterviewRound]:
    """The rounds that start exactly then, else as far as both say; of a day alone, each of that
    day, with a time or not."""
    if when is None:
        return []
    exact = [round for round in known if when.at and _starts(round, when)]
    return exact or [round for round in known if _same(round, when)]


def _starts(round: InterviewRound, when: _When) -> bool:
    """Whether the round starts exactly then: at that time, or on that day, neither with a time."""
    return round.starts_at == when.at if when.at else round.starts_on == when.day


def _same(round: InterviewRound, when: _When) -> bool:
    """Whether the round starts then, as far as both say: a time and a day alone meet on the day,
    but a new time on the day of a done or cancelled round is another meeting's."""
    if round.starts_at is not None and when.at is not None:
        return round.starts_at == when.at
    day = rounds.start_day(round)
    return day == when.day and (round.status == "planned" or when.at is None)


def _made(round: InterviewRound, when: _When | None, before: _When) -> bool:
    """Whether the round already moved from that date to the new one, as far as both say, or to no
    date. One that may still be at its former date did not."""
    if round.was_on != before.day or (before.at and round.was_at not in (None, before.at)):
        return False
    if when is None:
        return rounds.start_day(round) is None
    if _starts(round, when) or (round.starts_at is not None and when.at is not None):
        return _starts(round, when)
    return rounds.start_day(round) == when.day and not _same(round, before)


def _past(when: _When, received_at: datetime) -> bool:
    return when.at < received_at if when.at else when.day < rounds.day_of(received_at)


def _when(text: str, zone: str) -> _When | None:
    """The date the agent wrote, a local time of that zone; none when it is not a real one."""
    try:
        return _When(date.fromisoformat(text), None)
    except ValueError:
        pass
    try:
        local = datetime.fromisoformat(text)
        if local.tzinfo is not None:  # is it the mail's zone, or the agent's own conversion?
            return None
        known = _zone(zone) if zone else None
        if zone and known is None:
            return _When(local.date(), None)
        at = local.replace(tzinfo=known).astimezone(UTC).replace(tzinfo=None)  # none: this machine
        return _When(rounds.day_of(at), at)
    except (ValueError, OverflowError, OSError):  # the last two: out of the years dates hold
        return None


def _zone(name: str) -> tzinfo | None:
    """The time zone of that IANA name or offset from UTC, none when there is none."""
    try:
        if offset := _OFFSET.fullmatch(name):
            sign, hours, minutes = offset.groups()
            ahead = timedelta(hours=int(hours), minutes=int(minutes or 0))
            return timezone(-ahead if sign == "-" else ahead)
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):  # unknown, malformed, or a folder of zones
        return None


def _link(link: str, text: str) -> str | None:
    """The link when the mail's text holds it whole, and it is one a round takes."""
    link = link.strip().rstrip(_AFTER_URL)
    if link not in {url.rstrip(_AFTER_URL) for url in _URL.findall(text)} or len(link) > MAX_LINK:
        return None
    try:
        rounds.check_link(link)
    except ValueError:
        return None
    return link
