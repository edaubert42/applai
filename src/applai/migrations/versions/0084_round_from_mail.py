"""Applications: which values of an interview round a mail wrote, and the day it gave with no time
(#1507). The candidate typed every value of the rounds already there.

Revision ID: 0084
Revises: 0083
"""

import sqlalchemy as sa
from alembic import op

revision = "0084"
down_revision: str | None = "0083"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "interview_rounds",
        sa.Column("from_mail", sa.JSON(), server_default="[]", nullable=False),
    )
    op.add_column("interview_rounds", sa.Column("starts_on", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("interview_rounds", "starts_on")
    op.drop_column("interview_rounds", "from_mail")
