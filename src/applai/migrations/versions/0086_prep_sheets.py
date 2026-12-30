"""Applications: the prep sheet of each interview round, and why the last one failed (#1508).

Revision ID: 0086
Revises: 0085
"""

import sqlalchemy as sa
from alembic import op

revision = "0086"
down_revision: str | None = "0085"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("interview_rounds", sa.Column("prep_sheet", sa.JSON(), nullable=True))
    op.add_column("interview_rounds", sa.Column("prep_error", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("interview_rounds", "prep_error")
    op.drop_column("interview_rounds", "prep_sheet")
