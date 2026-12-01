"""Allow draft_answers.agent_run_id to be NULL for demo history answers without agent runs.

Revision ID: 0031
Revises: 0030
"""

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision: str | None = "0030"
branch_labels: str | None = None
depends_on: str | None = None


def _alter_agent_run_id(*, nullable: bool) -> None:
    # labels.answer_id references draft_answers.id while foreign keys stay ON (database.py).
    # Clearing and restoring those links inside the transaction lets SQLite rebuild draft_answers.
    conn = op.get_bind()
    saved = conn.execute(
        sa.text("SELECT id, answer_id FROM labels WHERE answer_id IS NOT NULL")
    ).fetchall()
    if saved:
        conn.execute(sa.text("UPDATE labels SET answer_id = NULL WHERE answer_id IS NOT NULL"))
    with op.batch_alter_table("draft_answers") as batch:
        batch.alter_column("agent_run_id", existing_type=sa.Integer(), nullable=nullable)
    if saved:
        conn.execute(
            sa.text("UPDATE labels SET answer_id = :answer_id WHERE id = :id"),
            [{"id": row[0], "answer_id": row[1]} for row in saved],
        )


def upgrade() -> None:
    _alter_agent_run_id(nullable=True)


def downgrade() -> None:
    _alter_agent_run_id(nullable=False)
