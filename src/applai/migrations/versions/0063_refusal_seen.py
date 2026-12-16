"""Applications: when the candidate saw a refusal read in a mail; those already recorded are seen.

Revision ID: 0063
Revises: 0062
"""

import sqlalchemy as sa
from alembic import op

revision = "0063"
down_revision: str | None = "0062"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("refusal_seen_at", sa.DateTime(), nullable=True))
    op.execute(
        "UPDATE applications SET refusal_seen_at = CURRENT_TIMESTAMP"
        " WHERE refusal_quote IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_column("applications", "refusal_seen_at")
