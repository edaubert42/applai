"""Watch: each search of LinkedIn's public offers page, when it was asked and read (#1419).

Revision ID: 0075
Revises: 0074
"""

import sqlalchemy as sa
from alembic import op

revision = "0075"
down_revision: str | None = "0074"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "linkedin_searches",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("query", sa.String(), nullable=False),
        sa.Column("asked_at", sa.DateTime(), nullable=False),
        sa.Column("read_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_linkedin_searches")),
        sa.UniqueConstraint("user_id", "query", name=op.f("uq_linkedin_searches_user_id_query")),
    )


def downgrade() -> None:
    op.drop_table("linkedin_searches")
