"""The tab of an application's filling agent, locked against sending until final validation
(ADR 0011), and when the extension reported the lock set.

Revision ID: 0038
Revises: 0037
"""

import sqlalchemy as sa
from alembic import op

revision = "0038"
down_revision: str | None = "0037"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("lock_tab", sa.Integer(), nullable=True))
    op.add_column("applications", sa.Column("lock_set_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "lock_set_at")
    op.drop_column("applications", "lock_tab")
