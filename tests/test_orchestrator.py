from datetime import UTC, datetime
from itertools import count
from typing import Any

import pytest
from sqlalchemy import Engine, bindparam, func, select, update
from sqlalchemy.orm import Session

from applai.models import Application, Offer, StateChange
from applai.orchestrator import Actor, StaleStateError, TransitionError, move

type Item = Offer | Application

# The issue's table, written out here so a wrong table in the code fails these tests.
OFFER_MOVES = {
    ("new", "screened_out"): "watch",
    ("new", "described"): "watch",
    ("described", "triaged"): "triage",
    ("described", "screened_out"): "watch",  # a rule found after Triage (#107)
    ("triaged", "screened_out"): "watch",  # a rule found on a re-read text (#167)
    ("later", "screened_out"): "watch",  # likewise: a closed page, a new profile rule (#415)
    ("triaged", "accepted"): "candidate",
    ("triaged", "declined"): "candidate",
    ("triaged", "later"): "candidate",
    ("later", "accepted"): "candidate",
    ("later", "declined"): "candidate",
    ("screened_out", "accepted"): "candidate",
    # Copilot: the candidate's click accepts an offer at any stage, an earlier decline too (#608).
    ("new", "accepted"): "candidate",
    ("described", "accepted"): "candidate",
    ("declined", "accepted"): "candidate",
}
APPLICATION_CHAIN = [
    ("created", "form_captured", "form_capture"),
    ("form_captured", "drafted", "drafting"),
    ("drafted", "answers_checked", "candidate"),
    ("answers_checked", "filled", "filling"),
    ("filled", "reviewed", "review"),
    ("reviewed", "form_checked", "candidate"),
    ("form_checked", "validated", "candidate"),
    ("validated", "sent", "candidate"),
]
APPLICATION_MOVES = {(origin, to): actor for origin, to, actor in APPLICATION_CHAIN} | {
    (origin, end): "candidate" for origin, _, _ in APPLICATION_CHAIN for end in ("sent", "dropped")
}  # sent from any stage: a send the candidate made outside applAI (#288)
# A later page of a form that asks open questions goes through its own answers gate (#291).
APPLICATION_MOVES[("answers_checked", "form_captured")] = "form_capture"
# So does a page the form_filler met past those read, holding the letter's slot (#919).
APPLICATION_MOVES[("reviewed", "form_captured")] = "form_capture"
# A form filled again is checked again: its gates are passed again (#352).
APPLICATION_MOVES[("form_checked", "reviewed")] = "filling"
APPLICATION_MOVES[("validated", "reviewed")] = "filling"
# The company says no to a sent application, and the candidate's undo (#796).
APPLICATION_MOVES[("sent", "refused")] = "candidate"
APPLICATION_MOVES[("refused", "sent")] = "candidate"
# The candidate reopens the answers past their gate, below validated (#816, ADR 0003).
for _reopened in ("answers_checked", "filled", "reviewed", "form_checked"):
    APPLICATION_MOVES[(_reopened, "drafted")] = "candidate"
# The candidate has the form read again (#1321).
APPLICATION_MOVES[("drafted", "form_captured")] = "candidate"
APPLICATION_MOVES[("filled", "form_captured")] = "candidate"
# The candidate takes over, in its own tab, a form an agent filled (#1380).
APPLICATION_MOVES[("reviewed", "filled")] = "candidate"
APPLICATION_MOVES[("form_checked", "filled")] = "candidate"
# The candidate alone rescues a dropped application, back to a stage it can be dropped from,
# and only as a rescue: no gate's move takes a dropped application (#824).
RESCUES = [("dropped", origin) for origin, _, _ in APPLICATION_CHAIN]
# The supervisor drops an application whose offer the site closed, below validated (#471).
BELOW_VALIDATED = ["created", "form_captured", "drafted", "answers_checked", "filled", "reviewed",
                   "form_checked"]  # fmt: skip
OFFER_STATES = sorted({state for pair in OFFER_MOVES for state in pair})
APPLICATION_STATES = sorted({state for pair in APPLICATION_MOVES for state in pair})
ACTORS = ["watch", "triage", "candidate", "form_capture", "drafting", "filling", "review",
          "supervisor", "fast_apply", "copilot"]  # fmt: skip
AGENTS = [actor for actor in ACTORS if actor not in ("candidate", "fast_apply", "copilot")]
# Fast apply passes the answers and form gates, never the send (#473, ADR 0012).
FAST_APPLY_GATES = [("drafted", "answers_checked"), ("reviewed", "form_checked"),
                    ("form_checked", "validated")]  # fmt: skip
# Copilot passes the answers gate only, of an application copilot took (#618, ADR 0014).
COPILOT_GATES = [("drafted", "answers_checked")]
GATES = ["accepted", "answers_checked", "form_checked", "validated", "sent"]
TERMINAL = {"application": ["dropped"]}
# Each pair and the set of actors allowed to make it.
MOVES = {
    kind: {pair: {actor} for pair, actor in moves.items()}
    for kind, moves in (("offer", OFFER_MOVES), ("application", APPLICATION_MOVES))
}
for _origin in BELOW_VALIDATED:
    MOVES["application"][(_origin, "dropped")].add("supervisor")
MOVES["application"][("created", "dropped")].add("form_capture")  # a duplicate's form (#1456)
for _gate in FAST_APPLY_GATES:
    MOVES["application"][_gate].add("fast_apply")
for _gate in COPILOT_GATES:
    MOVES["application"][_gate].add("copilot")
for _origin in ("answers_checked", "reviewed"):  # a form read again (#1321)
    MOVES["application"][(_origin, "form_captured")].add("candidate")
MOVES["application"][("sent", "refused")].add("watch")  # a refusal read in a mail (#797)
STATES = {"offer": OFFER_STATES, "application": APPLICATION_STATES}

_urls = count()


def _offer(session: Session, state: str) -> Offer:
    offer = Offer(
        user_id=1,
        url=f"https://jobs.example.org/brindille-logistique/{next(_urls)}",
        title="Data engineer",
        company="Brindille Logistique",
        state=state,
    )
    session.add(offer)
    session.flush()
    return offer


def _item(session: Session, kind: str, state: str, copilot: bool = True) -> Item:
    """An offer or an application already in state, put there directly to set up a case; the
    application copilot took unless copilot is False."""
    if kind == "offer":
        return _offer(session, state)
    taken = datetime(2026, 12, 7, 9, 0) if copilot else None
    application = Application(user_id=1, offer_id=_offer(session, "accepted").id, state=state,
                              copilot_at=taken)  # fmt: skip
    session.add(application)
    session.flush()
    return application


def _changes(session: Session, item: Item) -> list[StateChange]:
    column = StateChange.offer_id if isinstance(item, Offer) else StateChange.application_id
    return list(session.scalars(select(StateChange).where(column == item.id)))


def _stored_state(session: Session, item: Item) -> str:
    model = type(item)
    state = session.scalar(select(model.state).where(model.id == item.id))
    assert state is not None
    return state


def _all_moves() -> list[tuple[str, str, str, str]]:
    return [
        (kind, origin, to, actor)
        for kind, moves in MOVES.items()
        for (origin, to), actors in moves.items()
        for actor in sorted(actors)
    ]


@pytest.mark.parametrize(("kind", "origin", "to", "actor"), _all_moves())
def test_each_transition_made_by_its_actor_succeeds_and_is_recorded(
    engine: Engine, kind: str, origin: str, to: str, actor: str
):
    with Session(engine) as session:
        item = _item(session, kind, origin)
        session.commit()
        item_id, model = item.id, type(item)
        before = datetime.now(UTC).replace(tzinfo=None)

        move(session, item, to, actor)
        session.commit()
        after = datetime.now(UTC).replace(tzinfo=None)

    with Session(engine) as session:
        item = session.get_one(model, item_id)
        assert item.state == to
        changes = [change for change in _changes(session, item) if change.from_state == origin]
        assert len(changes) == 1
        change = changes[0]
        assert (change.from_state, change.to_state, change.actor) == (origin, to, actor)
        assert before <= change.changed_at <= after
        assert change.user_id == item.user_id
        if isinstance(item, Application):
            assert (change.offer_id, change.application_id) == (item.offer_id, item.id)
        else:
            assert change.application_id is None


@pytest.mark.parametrize("kind", ["offer", "application"])
def test_every_other_pair_and_every_other_actor_is_refused_and_changes_nothing(
    engine: Engine, kind: str
):
    refused = 0
    with Session(engine) as session:
        for origin in STATES[kind]:
            for to in STATES[kind]:
                for actor in ACTORS:
                    if actor in MOVES[kind].get((origin, to), set()):
                        continue
                    item = _item(session, kind, origin)

                    with pytest.raises(TransitionError) as error:
                        move(session, item, to, actor)

                    assert not isinstance(error.value, StaleStateError)
                    message = str(error.value)
                    for name in (origin, to, actor):
                        assert name in message, (origin, to, actor)
                    assert item.state == origin
                    assert _stored_state(session, item) == origin
                    assert _changes(session, item) == []
                    refused += 1
    states = len(STATES[kind])
    allowed = sum(len(actors) for actors in MOVES[kind].values())
    assert refused == states * states * len(ACTORS) - allowed


@pytest.mark.parametrize("kind", ["offer", "application"])
def test_no_agent_actor_can_reach_a_gate_state(engine: Engine, kind: str):
    with Session(engine) as session:
        for origin in STATES[kind]:
            for gate in [state for state in GATES if state in STATES[kind]]:
                for actor in AGENTS:
                    item = _item(session, kind, origin)

                    with pytest.raises(TransitionError):
                        move(session, item, gate, actor)

                    assert _stored_state(session, item) == origin
                    assert session.scalar(select(func.count()).select_from(StateChange)) == 0


def test_copilot_cannot_pass_the_answers_gate_of_an_application_copilot_did_not_take(
    engine: Engine,
):
    with Session(engine) as session:
        item = _item(session, "application", "drafted", copilot=False)

        with pytest.raises(TransitionError) as error:
            move(session, item, "answers_checked", Actor.COPILOT)

        assert not isinstance(error.value, StaleStateError)
        assert "copilot" in str(error.value)
        assert _stored_state(session, item) == "drafted"
        assert _changes(session, item) == []


@pytest.mark.parametrize("origin", ["new", "described", "triaged", "later", "screened_out",
                                    "declined"])  # fmt: skip
def test_accepting_an_offer_creates_its_application_in_the_same_transaction(
    engine: Engine, origin: str
):
    with Session(engine) as session:
        offer = _offer(session, origin)
        session.commit()
        offer_id = offer.id

        move(session, offer, "accepted", Actor.CANDIDATE)
        session.rollback()

        assert _stored_state(session, offer) == origin
        assert session.scalars(select(Application)).all() == []

        move(session, offer, "accepted", Actor.CANDIDATE)
        session.commit()

    with Session(engine) as session:
        application = session.scalars(select(Application)).one()
        assert (application.offer_id, application.state) == (offer_id, "created")
        changes = _changes(session, application)
        assert [(c.from_state, c.to_state, c.actor) for c in changes] == [
            (None, "created", "candidate")
        ]


@pytest.mark.parametrize(
    ("kind", "origin", "to", "actor"),
    [
        ("offer", "described", "triaged", "triage"),
        ("offer", "triaged", "accepted", "candidate"),
        ("application", "drafted", "answers_checked", "candidate"),
    ],
)
def test_a_second_session_moving_from_the_same_read_state_is_refused_as_stale(
    engine: Engine, kind: str, origin: str, to: str, actor: str
):
    with Session(engine) as setup:
        item = _item(setup, kind, origin)
        item_id, model = item.id, type(item)
        setup.commit()

    with Session(engine) as first, Session(engine) as second:
        first_item = first.get_one(model, item_id)
        second_item = second.get_one(model, item_id)
        assert first_item.state == second_item.state == origin

        move(first, first_item, to, actor)
        first.commit()
        with pytest.raises(StaleStateError) as error:
            move(second, second_item, to, actor)
        second.rollback()

        for name in (origin, to, actor):
            assert name in str(error.value)

    with Session(engine) as session:
        item = session.get_one(model, item_id)
        assert item.state == to
        assert [c.to_state for c in _changes(session, item) if c.from_state == origin] == [to]
        applications = session.scalar(select(func.count()).select_from(Application))
        assert applications == (1 if kind == "application" or to == "accepted" else 0)


@pytest.mark.parametrize(
    ("kind", "terminal"),
    [(kind, state) for kind, states in TERMINAL.items() for state in states],
)
def test_dropped_is_terminal(engine: Engine, kind: str, terminal: str):
    with Session(engine) as session:
        for to in STATES[kind]:
            for actor in ACTORS:
                item = _item(session, kind, terminal)

                with pytest.raises(TransitionError):
                    move(session, item, to, actor)

                assert _stored_state(session, item) == terminal


@pytest.mark.parametrize(("origin", "to"), RESCUES)
def test_the_candidate_rescues_a_dropped_application_to_each_stage(
    engine: Engine, origin: str, to: str
):
    with Session(engine) as session:
        item = _item(session, "application", origin)

        change = move(session, item, to, "candidate", rescue=True)
        session.commit()

        assert _stored_state(session, item) == to
        assert (change.from_state, change.to_state, change.actor) == (origin, to, "candidate")


def test_a_rescue_is_only_the_candidates_and_only_out_of_dropped(engine: Engine):
    with Session(engine) as session:
        for origin in STATES["application"]:
            for to in STATES["application"]:
                for actor in ACTORS:
                    if (origin, to) in RESCUES and actor == "candidate":
                        continue
                    item = _item(session, "application", origin)

                    with pytest.raises(TransitionError):
                        move(session, item, to, actor, rescue=True)

                    assert _stored_state(session, item) == origin
                    assert _changes(session, item) == []
        offer = _item(session, "offer", "screened_out")
        with pytest.raises(TransitionError):
            move(session, offer, "accepted", "candidate", rescue=True)


def test_a_state_assigned_outside_move_is_refused_at_flush(engine: Engine):
    with Session(engine) as session:
        offer = _offer(session, "triaged")
        session.commit()

        offer.state = "accepted"
        with pytest.raises(ValueError, match="move"):
            session.flush()
        session.rollback()

        assert _stored_state(session, offer) == "triaged"


def _core_update(item: Item, form: str, run: str, column: str, value: object) -> tuple[Any, Any]:
    """A Core UPDATE of item that sets column to value, and the parameters to run it with.

    form "values" sets it in the statement; "parameters" in the parameters it runs with.
    """
    model = type(item)
    if form == "values":
        return update(model).where(model.id == item.id).values({column: value}), None
    if run == "session":  # the ORM's bulk update by primary key
        return update(model), [{"id": item.id, column: value}]
    statement = update(model).where(model.id == bindparam("item_id"))
    return statement, [{"item_id": item.id, column: value}]


@pytest.mark.parametrize(
    ("kind", "origin", "gate"),
    [("offer", "triaged", "accepted"), ("application", "drafted", "sent")],
)
@pytest.mark.parametrize("form", ["values", "parameters"])
@pytest.mark.parametrize("run", ["session", "connection"])
def test_a_core_update_setting_a_state_outside_move_is_refused(
    engine: Engine, kind: str, origin: str, gate: str, form: str, run: str
):
    with Session(engine) as session:
        item = _item(session, kind, origin)
        session.commit()
        model, item_id = type(item), item.id

        def execute(column: str, value: object) -> None:
            statement, parameters = _core_update(item, form, run, column, value)
            if run == "session":
                session.execute(statement, parameters)
            else:
                session.connection().execute(statement, parameters)

        with pytest.raises(ValueError, match="move"):
            execute("state", gate)
        session.rollback()

        assert _stored_state(session, item) == origin
        assert session.scalar(select(func.count()).select_from(StateChange)) == 0

        # The guard is about the state: the same UPDATE of another column goes through.
        execute("user_id", 2)
        session.commit()
        assert session.scalar(select(model.user_id).where(model.id == item_id)) == 2
