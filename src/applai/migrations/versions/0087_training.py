"""Applications: the questions trained on for an interview round, and each attempt (#1509).

Revision ID: 0087
Revises: 0086
"""

import sqlalchemy as sa
from alembic import op

revision = "0087"
down_revision: str | None = "0086"
branch_labels: str | None = None
depends_on: str | None = None


def _round(table: str, column: str) -> sa.ForeignKeyConstraint:
    """A round deleted leaves what was trained on it."""
    name = op.f(f"fk_{table}_{column}_interview_rounds")
    return sa.ForeignKeyConstraint(
        [column], ["interview_rounds.id"], name=name, ondelete="SET NULL"
    )


def upgrade() -> None:
    op.create_table(
        "training_questions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("round_id", sa.Integer(), nullable=True),
        sa.Column("added", sa.Boolean(), nullable=False),
        sa.Column("language", sa.String(), nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("translation", sa.String(), nullable=True),
        sa.Column("translation_error", sa.String(), nullable=True),
        sa.Column("mark", sa.String(), nullable=True),
        sa.Column("marked_round_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        _round("training_questions", "round_id"),
        _round("training_questions", "marked_round_id"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_questions")),
    )
    op.create_table(
        "training_attempts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("question_id", sa.Integer(), nullable=False),
        sa.Column("round_id", sa.Integer(), nullable=True),
        sa.Column("answer", sa.String(), nullable=False),
        sa.Column("feedback", sa.JSON(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["training_questions.id"],
            name=op.f("fk_training_attempts_question_id_training_questions"),
        ),
        _round("training_attempts", "round_id"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_attempts")),
    )
    for table, column in (
        ("training_questions", "round_id"),
        ("training_questions", "marked_round_id"),
        ("training_attempts", "question_id"),
        ("training_attempts", "round_id"),
    ):
        op.create_index(op.f(f"ix_{table}_{column}"), table, [column])


def downgrade() -> None:
    op.drop_table("training_attempts")
    op.drop_table("training_questions")
