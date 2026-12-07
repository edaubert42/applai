"""Copilot send (ADR 0014): stored page field reads, unconfirmed send and finish-by-hand times.

Revision ID: 0046
Revises: 0045
"""

import sqlalchemy as sa
from alembic import op

revision = "0046"
down_revision: str | None = "0045"
branch_labels: str | None = None
depends_on: str | None = None

_COLUMNS = (
    ("copilot_fields", sa.JSON()),
    ("copilot_send_unconfirmed_at", sa.DateTime()),
    ("copilot_by_hand_at", sa.DateTime()),
)


def upgrade() -> None:
    for name, kind in _COLUMNS:
        op.add_column("applications", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column("applications", name)
