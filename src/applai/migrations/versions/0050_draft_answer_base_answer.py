"""The base answer an answer was copied from, by code (applai.texts.drafting.BASE_QUESTIONS).

Revision ID: 0050
Revises: 0049
"""

import sqlalchemy as sa
from alembic import op

revision = "0050"
down_revision: str | None = "0049"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("draft_answers", sa.Column("base_answer", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("draft_answers", "base_answer")
