"""Watch: LinkedIn's warnings on the candidate's account, and the offers that wait for it (#1422).

Revision ID: 0076
Revises: 0075
"""

import sqlalchemy as sa
from alembic import op

revision = "0076"
down_revision: str | None = "0075"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "linkedin_stops",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(), nullable=False),
        sa.Column("stopped_at", sa.DateTime(), nullable=False),
        sa.Column("resumed_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_linkedin_stops")),
    )
    op.add_column("offers", sa.Column("linkedin_waited_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("offers", "linkedin_waited_at")
    op.drop_table("linkedin_stops")
