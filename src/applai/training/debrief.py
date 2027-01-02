"""The debrief of an interview round: what the candidate notes after it, and what it changes.

Its hard questions join the candidate's questions to work on (applai.training.questions), its next
step adds the next round or fills one already planned, and the next prep sheet is told of it
(applai.pipeline.prep_sheet). None of it is a fact. A refusal is no part of it: it has its own
route, and an application already refused, or archived, keeps the next step noted before.

version counts the saves: a page that saves over a version it did not read is refused, unless it
sends again what is stored already, its answer lost. A debrief adds one round at most (next_round).
save writes in the caller's session, under the database's write lock.
"""

from datetime import date
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from applai import rounds
from applai.models import Application, InterviewRound
from applai.orchestrator import ApplicationState
from applai.training import questions

_Text = Annotated[str, Field(max_length=5000)]
_NONE: dict[str, Any] = {"version": 0, "questions": [], "next": None, "next_round": None}


class NotSaved(Exception):
    """Why nothing of a debrief is saved: a code the page words (debrief.problem.*)."""


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Asked(_Body):
    """A question the round asked. hard: to work on."""

    text: str = Field(min_length=1, max_length=500)
    hard: bool


class Another(_Body):
    """Another round. pick: the planned one it fills, new to add one, none when the page knows no
    planned one. A kind or date left out leaves the one picked as it is."""

    step: Literal["round"]
    pick: int | Literal["new"] | None
    kind: rounds.Kind = "other"
    starts_at: AwareDatetime | None = None


class Waiting(_Body):
    """Waiting for the company, maybe until the day it gave for its answer."""

    step: Literal["waiting"]
    answer_on: date | None


class Written(_Body):
    """A debrief as the candidate writes it, whole. version: the one the page read, 0 for none."""

    version: int
    questions: list[Asked] = Field(max_length=50)
    went_well: _Text
    was_hard: _Text
    next: Annotated[Another | Waiting, Field(discriminator="step")] | None


class Saved(BaseModel):
    version: int


def save(
    session: Session, application: Application, round: InterviewRound, body: Written
) -> InterviewRound | None:
    """Save the debrief of a round of a sent or refused application, with what it changes, or
    raise NotSaved, or ValidationError for a date the next round cannot take: the caller then
    writes nothing. Returns the round it added, if any."""
    stored = round.debrief or _NONE
    written = body.model_dump(mode="json", exclude={"version"}, exclude_unset=True)
    closed = None  # why no next step is noted any more
    if application.state == ApplicationState.REFUSED:
        closed = "debrief_refused"
    elif application.archived_at is not None:
        closed = "debrief_archived"
    if closed and body.next is None:
        written["next"] = stored["next"]
    if body.version != stored["version"]:
        if written.items() <= stored.items():
            return None
        raise NotSaved("debrief_changed")
    if closed and body.next is not None:
        raise NotSaved(closed)
    added, next_round = None, stored["next_round"]
    if isinstance(body.next, Another):
        planned = _planned(session, round, body.next, next_round)
        if planned is None:
            planned = added = _add(session, application, body.next)
        else:
            changes = body.next.model_dump(include={"kind", "starts_at"}, exclude_unset=True)
            rounds.change(planned, changes)
        next_round = planned.id
    before, now = _hard(stored), _hard(written)
    questions.work_on(
        session,
        round,
        [text for text in now if text not in before],
        [text for text in before if text not in now],
    )
    round.debrief = written | {"version": body.version + 1, "next_round": next_round}
    return added


def _hard(debrief: dict[str, Any]) -> list[str]:
    return [asked["text"] for asked in debrief["questions"] if asked["hard"]]


def _planned(
    session: Session, round: InterviewRound, following: Another, mine: int | None
) -> InterviewRound | None:
    """The planned round the next step fills: the one picked, else the one this debrief gave before
    (mine), none to add one. NotSaved when the one picked is no longer planned, or when the page did
    not know of a planned one: which is it?"""
    all = rounds.of(session, round.application_id)
    planned = {other.id: other for other in all if other.status == "planned" and other != round}
    if isinstance(following.pick, int):
        if following.pick not in planned:
            raise NotSaved("debrief_pick")
        return planned[following.pick]
    if mine in planned:
        return planned[mine]
    if following.pick is None and planned:
        raise NotSaved("debrief_pick")
    return None


def _add(session: Session, application: Application, following: Another) -> InterviewRound:
    written = rounds.Written(
        kind=following.kind,
        starts_at=following.starts_at,
        ends_at=None,
        person=None,
        link=None,
        status="planned",
    )
    return rounds.add(session, application, written)


def told(session: Session, round: InterviewRound) -> list[dict[str, Any]]:
    """What the prep sheet of the round is told of the debriefs of the application's rounds held
    before it, or whose next step it is though listed before them, in order: none of one with
    nothing written."""
    said: list[dict[str, Any]] = []
    for earlier in rounds.of(session, round.application_id):
        debrief = earlier.debrief
        if debrief is None or earlier.status != "done":
            continue
        following: dict[str, Any] = debrief["next"] or {}
        filled = following.get("step") == "round" and debrief["next_round"] == round.id
        if earlier.position >= round.position and not filled:
            continue
        parts = {
            "questions_asked": [asked["text"] for asked in debrief["questions"]],
            "questions_hard": _hard(debrief),
            "went_well": debrief["went_well"],
            "was_hard": debrief["was_hard"],
        }
        if known := {name: part for name, part in parts.items() if part}:
            said.append({"kind": earlier.kind} | known)
    return said
