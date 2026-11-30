"""Remark labels (passage and keep flag) and in-progress rewrite state on applications.

Revision ID: 0029
Revises: 0028
"""

import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision: str | None = "0028"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("labels", sa.Column("passage", sa.String(), nullable=True))
    op.add_column("labels", sa.Column("keep", sa.Boolean(), nullable=True))
    op.add_column("applications", sa.Column("rewrite_state", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "rewrite_state")
    op.drop_column("labels", "keep")
    op.drop_column("labels", "passage")
