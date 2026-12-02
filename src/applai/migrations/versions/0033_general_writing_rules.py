"""General writing rules: a rule the candidate adds in Settings has no application.

Revision ID: 0033
Revises: 0032
"""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision: str | None = "0032"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("writing_rules") as batch:
        batch.alter_column("application_id", existing_type=sa.Integer(), nullable=True)


def downgrade() -> None:
    # A general rule has no application to point to before this revision.
    op.execute("DELETE FROM writing_rules WHERE application_id IS NULL")
    with op.batch_alter_table("writing_rules") as batch:
        batch.alter_column("application_id", existing_type=sa.Integer(), nullable=False)
