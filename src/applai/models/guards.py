"""The guards that refuse a state set by hand: a state changes only through the orchestrator's
move(). They sit apart from base.py because they name Offer and Application, which import it."""

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import Connection, Engine, Executable, Update, event, inspect
from sqlalchemy.orm import Mapper

from applai.models.applications import Application
from applai.models.offers import Offer

MOVE_OPTION = "applai_move"  # the execution option move() marks its own UPDATE with
_REFUSED = "a state changes only through applai.orchestrator.move()."


@event.listens_for(Offer, "before_update")
@event.listens_for(Application, "before_update")
def _refuse_a_state_set_by_hand(_: Mapper[Any], __: Connection, item: Offer | Application) -> None:
    # move() changes a state with its own UPDATE, never through an assigned attribute.
    if inspect(item).attrs.state.history.has_changes():
        raise ValueError(f"{type(item).__name__} {item.id}: {_REFUSED}")


@event.listens_for(Engine, "before_execute")
def _refuse_a_state_set_by_a_statement(
    _: Connection,
    statement: Executable,
    multiparams: Sequence[Mapping[str, Any]],
    params: Mapping[str, Any],
    execution_options: Mapping[str, Any],
) -> None:
    # Every engine's statements come here, from a session or straight on a connection.
    # Raw SQL strings do not, and applAI writes none.
    if not isinstance(statement, Update) or execution_options.get(MOVE_OPTION):
        return
    table = getattr(statement.table, "name", None)
    if table not in (Offer.__tablename__, Application.__tablename__):
        return
    # SQLAlchemy has no public way to read a statement's SET columns.
    values = statement._values or {}  # pyright: ignore[reportPrivateUsage]
    columns = {key if isinstance(key, str) else key.key for key in values}
    for parameters in (params, *multiparams):  # an UPDATE also sets the columns these name
        columns.update(parameters)
    if "state" in columns:
        raise ValueError(f"UPDATE of {table}: {_REFUSED}")
