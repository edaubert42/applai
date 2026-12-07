"""Copilot (ADR 0014): when the candidate's click took the application, from which tab, and the
language and photo they chose.

Revision ID: 0045
Revises: 0044
"""

import sqlalchemy as sa
from alembic import op

revision = "0045"
down_revision: str | None = "0044"
branch_labels: str | None = None
depends_on: str | None = None

_COLUMNS = (
    ("copilot_at", sa.DateTime()),
    ("copilot_tab_id", sa.Integer()),
    ("copilot_language", sa.String()),
    ("copilot_photo", sa.String()),
)


def upgrade() -> None:
    for name, kind in _COLUMNS:
        op.add_column("applications", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column("applications", name)
