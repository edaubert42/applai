"""Watch: each Google site: search on an ATS host, and when it was last read.

Revision ID: 0054
Revises: 0053
"""

import sqlalchemy as sa
from alembic import op

revision = "0054"
down_revision: str | None = "0053"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "ats_searches",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("query", sa.String(), nullable=False),
        sa.Column("read_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ats_searches")),
        sa.UniqueConstraint("user_id", "query", name=op.f("uq_ats_searches_user_id_query")),
    )


def downgrade() -> None:
    op.drop_table("ats_searches")
