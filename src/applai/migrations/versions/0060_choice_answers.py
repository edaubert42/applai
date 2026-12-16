"""Review: the candidate's answers to required choices the form_filler left blank, kept as base
answers.

Revision ID: 0060
Revises: 0059
"""

import sqlalchemy as sa
from alembic import op

revision = "0060"
down_revision: str | None = "0059"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "choice_answers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("folded", sa.String(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_choice_answers")),
        sa.UniqueConstraint("user_id", "folded", name=op.f("uq_choice_answers_user_id_folded")),
    )


def downgrade() -> None:
    op.drop_table("choice_answers")
