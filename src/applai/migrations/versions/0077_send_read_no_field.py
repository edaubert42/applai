"""Copilot's sends whose read listed no field (#1433): their false corrections and labels go.

Every filled field was recorded as one the candidate emptied. Such a send is now one not read
(applai.form.validation.record_send_corrections): no correction, and the sent label only.
Only a send copilot recorded, from filled or answers_checked: the extension's, from validated,
kept no read, so nothing proves its read was empty.

Revision ID: 0077
Revises: 0076
"""

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0077"
down_revision: str | None = "0076"
branch_labels: str | None = None
depends_on: str | None = None

_APPLICATIONS = sa.table(
    "applications",
    sa.column("id", sa.Integer),
    sa.column("state", sa.String),
    sa.column("copilot_at", sa.DateTime),
    sa.column("send_read_error", sa.String),
    *(
        sa.column(name, sa.JSON)
        for name in ("copilot_fields", "form_fields", "fill_fields", "filled_fields")
    ),
)
_MOVES = sa.table(
    "state_changes",
    sa.column("id", sa.Integer),
    sa.column("application_id", sa.Integer),
    sa.column("from_state", sa.String),
    sa.column("to_state", sa.String),
    sa.column("changed_at", sa.DateTime),
)
_CORRECTIONS = sa.table("send_corrections", sa.column("application_id", sa.Integer))
_LABELS = sa.table(
    "labels",
    sa.column("application_id", sa.Integer),
    sa.column("level", sa.String),
    sa.column("decision", sa.String),
    sa.column("created_at", sa.DateTime),
)


def _has_value(app: Any) -> bool:
    """Whether a field was filled with a value: a file input's is its files."""
    fields: list[Any] = app.fill_fields if app.fill_fields is not None else app.form_fields or []
    filled: list[Any] = app.filled_fields or []
    return any(
        entry.get("file" if fields[entry["field"]]["type"] == "file" else "value")
        for entry in filled
        if entry["field"] < len(fields)
    )


def upgrade() -> None:
    connection, apps, moves = op.get_bind(), _APPLICATIONS.c, _MOVES.c
    # The send is the first move to sent: a refusal undone moves it there again.
    first = sa.select(sa.func.min(moves.id)).where(moves.to_state == "sent")
    query = (
        sa.select(_APPLICATIONS, moves.changed_at.label("sent_at"))
        .join(_MOVES, moves.application_id == apps.id)
        .where(
            moves.id.in_(first.group_by(moves.application_id)),
            moves.from_state.in_(["filled", "answers_checked"]),
            apps.state.in_(["sent", "refused"]),
            apps.copilot_at.is_not(None),
        )
    )
    for app in connection.execute(query).all():
        read = app.copilot_fields
        if read is None or any(page["fields"] for page in read) or not _has_value(app):
            continue
        connection.execute(sa.delete(_CORRECTIONS).where(_CORRECTIONS.c.application_id == app.id))
        false = sa.or_(
            _LABELS.c.level == "answers",
            sa.and_(_LABELS.c.level == "application", _LABELS.c.decision == "validated"),
        )
        connection.execute(
            sa.delete(_LABELS).where(
                _LABELS.c.application_id == app.id, _LABELS.c.created_at >= app.sent_at, false
            )
        )
        connection.execute(
            sa.update(_APPLICATIONS)
            .where(apps.id == app.id)
            .values(send_read_error="send_not_read")
        )


def downgrade() -> None:
    pass  # the false corrections and labels are not kept: the applications stay as repaired
