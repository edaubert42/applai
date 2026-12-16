"""Review: the street answered in Review, kept as a base answer.

Revision ID: 0062
Revises: 0061
"""

import sqlalchemy as sa
from alembic import op

revision = "0062"
down_revision: str | None = "0061"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "street_answers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_street_answers")),
        sa.UniqueConstraint("user_id", name=op.f("uq_street_answers_user_id")),
    )


def downgrade() -> None:
    op.drop_table("street_answers")
