"""What the facts do not say, for an answer Drafting left to the candidate.

Revision ID: 0035
Revises: 0034
"""

import sqlalchemy as sa
from alembic import op

revision = "0035"
down_revision: str | None = "0034"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("draft_answers", sa.Column("missing", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("draft_answers", "missing")
