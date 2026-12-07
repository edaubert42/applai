"""The choices the form_filler agent made on a form, each with what it rests on, or blank.

Revision ID: 0044
Revises: 0043
"""

import sqlalchemy as sa
from alembic import op

revision = "0044"
down_revision: str | None = "0043"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("fill_choices", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "fill_choices")
