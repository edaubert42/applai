"""Filling: the fields the form_filler met on pages the form_reader did not reach.

Revision ID: 0051
Revises: 0050
"""

import sqlalchemy as sa
from alembic import op

revision = "0051"
down_revision: str | None = "0050"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("unread_fields", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "unread_fields")
