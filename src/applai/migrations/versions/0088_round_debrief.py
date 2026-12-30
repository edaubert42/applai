"""Applications: what the candidate noted after each interview round (#1510).

Revision ID: 0088
Revises: 0087
"""

import sqlalchemy as sa
from alembic import op

revision = "0088"
down_revision: str | None = "0087"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("interview_rounds", sa.Column("debrief", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("interview_rounds", "debrief")
