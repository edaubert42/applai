"""When the candidate turned fast apply on for an application, and the code of the problem
that stopped it (ADR 0012).

Revision ID: 0039
Revises: 0038
"""

import sqlalchemy as sa
from alembic import op

revision = "0039"
down_revision: str | None = "0038"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("fast_apply_at", sa.DateTime(), nullable=True))
    op.add_column("applications", sa.Column("fast_apply_stopped", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "fast_apply_stopped")
    op.drop_column("applications", "fast_apply_at")
