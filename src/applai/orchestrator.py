"""The only way an offer or an application changes state: move().

Each allowed transition has its set of actors, one but for a drop. Agents stay in their own
stage and every gate is the candidate's (ADR 0003): no agent can move anything to accepted,
answers_checked, form_checked, validated or sent; fast apply, authorized in advance, passes the
answers and form gates, never the send (ADR 0012); copilot passes the answers gate of an
application it took, whose answers the candidate checks in their tab (ADR 0014). Past the
answers gate and below validated, the candidate alone moves an application back to drafted, and
from drafted to reviewed back to form_captured, its form read again at their ask, and from
reviewed or form_checked back to filled, taken over in its tab (ADR 0023). The
supervisor's only move drops an application below validated whose offer the site closed
(control.supervisor). Form capture's only drop is of a created one whose form is another
application's (applai.offers.duplicates). dropped moves only back to a stage, the rescue to the one
it left, the candidate's (applai.form.validation), and sent only to refused, the company's no the
candidate records or the watch reads in a mail (applai.watch.replies), and back, the candidate's
undo; a declined offer is accepted again only by the candidate (copilot, ADR 0014).

move() writes in the caller's session and does not commit. It updates the row only if it
is still in the state the session read, so of two sessions that read the same state and
both move, the second is refused as stale instead of overwriting the first.
"""

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Any, cast

from sqlalchemy import CursorResult, update
from sqlalchemy.orm import Session

from applai.models import MOVE_OPTION, Application, Offer, OfferState, StateChange


class Actor(StrEnum):
    WATCH = "watch"
    TRIAGE = "triage"
    CANDIDATE = "candidate"
    FORM_CAPTURE = "form_capture"
    DRAFTING = "drafting"
    FILLING = "filling"
    REVIEW = "review"
    SUPERVISOR = "supervisor"
    FAST_APPLY = "fast_apply"  # the candidate's authorization given in advance (ADR 0012)
    COPILOT = "copilot"  # the candidate checks the answers in their own tab (ADR 0014)


class ApplicationState(StrEnum):
    CREATED = "created"
    FORM_CAPTURED = "form_captured"
    DRAFTED = "drafted"
    ANSWERS_CHECKED = "answers_checked"
    FILLED = "filled"
    REVIEWED = "reviewed"
    FORM_CHECKED = "form_checked"
    VALIDATED = "validated"
    SENT = "sent"
    REFUSED = "refused"  # the company said no to the sent application
    DROPPED = "dropped"


_O, _A = OfferState, ApplicationState

_OFFER_MOVES: dict[tuple[str, str], Actor] = {
    (_O.NEW, _O.SCREENED_OUT): Actor.WATCH,
    (_O.NEW, _O.DESCRIBED): Actor.WATCH,
    (_O.DESCRIBED, _O.TRIAGED): Actor.TRIAGE,
    (_O.DESCRIBED, _O.SCREENED_OUT): Actor.WATCH,  # a rule found after Triage: code decides
    (_O.TRIAGED, _O.SCREENED_OUT): Actor.WATCH,  # a rule found on a re-read text: code decides
    (_O.TRIAGED, _O.ACCEPTED): Actor.CANDIDATE,
    (_O.TRIAGED, _O.DECLINED): Actor.CANDIDATE,
    (_O.TRIAGED, _O.LATER): Actor.CANDIDATE,
    (_O.LATER, _O.SCREENED_OUT): Actor.WATCH,  # likewise: a closed page, a new profile rule
    (_O.LATER, _O.ACCEPTED): Actor.CANDIDATE,
    (_O.LATER, _O.DECLINED): Actor.CANDIDATE,
    (_O.SCREENED_OUT, _O.ACCEPTED): Actor.CANDIDATE,  # the candidate rescues an offer
    # Copilot (ADR 0014): the candidate's click on an open offer accepts it at any stage,
    # with no triage, and wins over an earlier decline.
    (_O.NEW, _O.ACCEPTED): Actor.CANDIDATE,
    (_O.DESCRIBED, _O.ACCEPTED): Actor.CANDIDATE,
    (_O.DECLINED, _O.ACCEPTED): Actor.CANDIDATE,
}
OFFER_TRANSITIONS: Mapping[tuple[str, str], frozenset[Actor]] = MappingProxyType(
    {pair: frozenset({actor}) for pair, actor in _OFFER_MOVES.items()}
)

# Past the answers gate, before final validation: a validated application keeps its send
# authorization (ADR 0003).
ANSWERS_REOPEN_STATES = (_A.ANSWERS_CHECKED, _A.FILLED, _A.REVIEWED, _A.FORM_CHECKED)
# The states whose form the candidate has read again (applai.texts.form_reader).
READ_AGAIN_STATES = (_A.DRAFTED, _A.ANSWERS_CHECKED, _A.FILLED, _A.REVIEWED)
_APPLICATION_STAGES: dict[tuple[str, str], Actor] = {
    (_A.CREATED, _A.FORM_CAPTURED): Actor.FORM_CAPTURE,
    (_A.FORM_CAPTURED, _A.DRAFTED): Actor.DRAFTING,
    (_A.DRAFTED, _A.ANSWERS_CHECKED): Actor.CANDIDATE,
    # The candidate has the form read again (READ_AGAIN_STATES; two more in _ALSO_BY).
    (_A.DRAFTED, _A.FORM_CAPTURED): Actor.CANDIDATE,
    (_A.FILLED, _A.FORM_CAPTURED): Actor.CANDIDATE,
    (_A.ANSWERS_CHECKED, _A.FILLED): Actor.FILLING,
    # A later page of a form read page by page asks open questions: its own answers gate.
    (_A.ANSWERS_CHECKED, _A.FORM_CAPTURED): Actor.FORM_CAPTURE,
    # So does a page the form_filler met past those read, when it joins the form (Review).
    (_A.REVIEWED, _A.FORM_CAPTURED): Actor.FORM_CAPTURE,
    (_A.FILLED, _A.REVIEWED): Actor.REVIEW,
    (_A.REVIEWED, _A.FORM_CHECKED): Actor.CANDIDATE,
    (_A.FORM_CHECKED, _A.VALIDATED): Actor.CANDIDATE,
    (_A.VALIDATED, _A.SENT): Actor.CANDIDATE,
    # A form filled again (applai.api.browser) is reviewed, then checked by the candidate, again.
    (_A.FORM_CHECKED, _A.REVIEWED): Actor.FILLING,
    (_A.VALIDATED, _A.REVIEWED): Actor.FILLING,
    # The candidate takes the filled form over in its tab (ADR 0023): filled, as copilot's stays.
    (_A.REVIEWED, _A.FILLED): Actor.CANDIDATE,
    (_A.FORM_CHECKED, _A.FILLED): Actor.CANDIDATE,
    # The company's no to a sent application, and its undo: the only moves of either state.
    (_A.SENT, _A.REFUSED): Actor.CANDIDATE,
    (_A.REFUSED, _A.SENT): Actor.CANDIDATE,
    # The candidate reopens the answers to correct a text (applai.api.form.reopen_answers).
    **{(state, _A.DRAFTED): Actor.CANDIDATE for state in ANSWERS_REOPEN_STATES},
}
# Who else makes a move: fast apply passes the gates (ADR 0012), copilot the answers gate
# (ADR 0014), and the watch records a refusal it read in a mail, which the candidate undoes.
_ALSO_BY: dict[tuple[str, str], set[Actor]] = {
    (_A.ANSWERS_CHECKED, _A.FORM_CAPTURED): {Actor.CANDIDATE},
    (_A.REVIEWED, _A.FORM_CAPTURED): {Actor.CANDIDATE},
    (_A.DRAFTED, _A.ANSWERS_CHECKED): {Actor.FAST_APPLY, Actor.COPILOT},
    (_A.REVIEWED, _A.FORM_CHECKED): {Actor.FAST_APPLY},
    (_A.FORM_CHECKED, _A.VALIDATED): {Actor.FAST_APPLY},
    (_A.SENT, _A.REFUSED): {Actor.WATCH},
}
_TERMINAL_APPLICATION = {_A.SENT, _A.DROPPED}
# Sent, whether the company said no or not; with dropped, no stage, gate or agent moves it on.
SENT_STATES = (_A.SENT, _A.REFUSED)
ENDED_STATES = (*SENT_STATES, _A.DROPPED)
# The states of a form filled once, which the candidate may ask to fill again.
FILL_AGAIN_STATES = (_A.FILLED, _A.REVIEWED, _A.FORM_CHECKED, _A.VALIDATED)
_LOCK_LIFTED = {_A.VALIDATED, _A.SENT, _A.DROPPED}  # lifts any filling agent's send lock (ADR 0011)
# From any stage the candidate drops an application, or records a send they made outside
# applAI (applai.form.validation); applAI's own route to sent stays validated -> sent. Below
# validated the supervisor also drops an application whose offer the site closed.
APPLICATION_TRANSITIONS: Mapping[tuple[str, str], frozenset[Actor]] = MappingProxyType(
    {
        pair: frozenset({actor, *_ALSO_BY.get(pair, set())})
        for pair, actor in _APPLICATION_STAGES.items()
    }
    | {
        (state, end): frozenset(
            {Actor.CANDIDATE, Actor.SUPERVISOR}
            if end == _A.DROPPED and state != _A.VALIDATED
            else {Actor.CANDIDATE}
        )
        for state in _A
        if state not in ENDED_STATES
        for end in _TERMINAL_APPLICATION
    }
    | {(_A.CREATED, _A.DROPPED): frozenset({Actor.CANDIDATE, Actor.SUPERVISOR, Actor.FORM_CAPTURE})}
)
# The candidate alone rescues a dropped application, back to a stage it can be dropped from.
# Apart from the table: a gate's move to its own state never takes a dropped application.
APPLICATION_RESCUES: Mapping[tuple[str, str], frozenset[Actor]] = MappingProxyType(
    {(_A.DROPPED, state): frozenset({Actor.CANDIDATE}) for state in _A if state not in ENDED_STATES}
)


class TransitionError(Exception):
    """A move the transition table does not allow for this actor."""

    def __init__(
        self, item: Offer | Application, from_state: str, to_state: str, actor: str, why: str
    ) -> None:
        self.from_state, self.to_state, self.actor = from_state, to_state, actor
        super().__init__(
            f"{type(item).__tablename__[:-1]} {item.id}: {actor} cannot move it"
            f" from {from_state} to {to_state}: {why}."
        )


class StaleStateError(TransitionError):
    """Another session moved the item after this one read its state."""


def move(
    session: Session, item: Offer | Application, to_state: str, actor: str, *, rescue: bool = False
) -> StateChange:
    """Move item to to_state as actor, record the change, and return it.

    Accepting an offer also creates its application, in created, in the same transaction.
    rescue: an application's move out of dropped (APPLICATION_RESCUES), and only that.
    Raises TransitionError for a move the table does not allow, StaleStateError if the item
    is no longer in the state the session read; then nothing is written.
    """
    session.flush()
    model = type(item)
    from_state = item.state
    transitions = (
        APPLICATION_RESCUES
        if rescue
        else OFFER_TRANSITIONS
        if isinstance(item, Offer)
        else APPLICATION_TRANSITIONS
    )
    allowed = transitions.get((from_state, to_state))
    if allowed is None:
        raise TransitionError(item, from_state, to_state, actor, "no such transition")
    if actor not in allowed:
        only = " or ".join(sorted(allowed))
        raise TransitionError(item, from_state, to_state, actor, f"only {only} can")
    if actor == Actor.COPILOT and not (isinstance(item, Application) and item.copilot_at):
        raise TransitionError(item, from_state, to_state, actor, "copilot did not take it")

    lifts_lock = isinstance(item, Application) and to_state in _LOCK_LIFTED
    values: dict[str, Any] = {"state": str(to_state)}
    # a step that succeeds: the last form read's failure is over; a drop's may be rescued
    if isinstance(item, Application) and to_state not in ENDED_STATES and not rescue:
        values["form_agent_error"] = values["form_agent_reason"] = None
    if lifts_lock:
        values["lock_tab"] = values["lock_set_at"] = values["resume_asked_at"] = None
        if to_state == ApplicationState.VALIDATED:
            values["send_tab"] = Application.lock_tab  # as it was: the form just checked is there
    result = session.execute(
        update(model)
        .where(model.id == item.id, model.state == from_state)
        .values(**values)
        .execution_options(synchronize_session=False, **{MOVE_OPTION: True})
    )
    if cast(CursorResult[Any], result).rowcount != 1:
        raise StaleStateError(item, from_state, to_state, actor, f"it is no longer in {from_state}")
    session.expire(item, [*values, "updated_at"])

    if isinstance(item, Offer):
        change = _record(session, item.user_id, item.id, None, from_state, to_state, actor)
        if to_state == OfferState.ACCEPTED:
            application = Application(
                user_id=item.user_id, offer_id=item.id, state=str(ApplicationState.CREATED)
            )
            session.add(application)
            session.flush()
            _record(session, item.user_id, item.id, application.id, None, _A.CREATED, actor)
    else:
        change = _record(session, item.user_id, item.offer_id, item.id, from_state, to_state, actor)
    session.flush()
    return change


def _record(
    session: Session,
    user_id: int,
    offer_id: int,
    application_id: int | None,
    from_state: str | None,
    to_state: str,
    actor: str,
) -> StateChange:
    change = StateChange(
        user_id=user_id,
        offer_id=offer_id,
        application_id=application_id,
        from_state=from_state,
        to_state=str(to_state),
        actor=str(actor),
    )
    session.add(change)
    return change
