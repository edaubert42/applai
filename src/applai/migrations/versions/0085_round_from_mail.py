"""Applications: which values of an interview round a mail wrote, the day it gave with no time, and
the day and time the round had before it moved (#1507). The candidate typed every value of the
rounds already there.

Revision ID: 0085
Revises: 0084
"""

import sqlalchemy as sa
from alembic import op

revision = "0085"
down_revision: str | None = "0084"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "interview_rounds",
        sa.Column("from_mail", sa.JSON(), server_default="[]", nullable=False),
    )
    op.add_column("interview_rounds", sa.Column("starts_on", sa.Date(), nullable=True))
    op.add_column("interview_rounds", sa.Column("was_on", sa.Date(), nullable=True))
    op.add_column("interview_rounds", sa.Column("was_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("interview_rounds", "was_at")
    op.drop_column("interview_rounds", "was_on")
    op.drop_column("interview_rounds", "starts_on")
    op.drop_column("interview_rounds", "from_mail")
