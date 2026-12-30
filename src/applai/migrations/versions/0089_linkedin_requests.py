"""Watch: each request to a public LinkedIn page is kept; the refusals of a search are not counted
any more, as the candidate's account runs it from the first one (#1534).

Revision ID: 0089
Revises: 0088
"""

import sqlalchemy as sa
from alembic import op

revision = "0089"
down_revision: str | None = "0088"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "linkedin_requests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("offer_id", sa.Integer(), nullable=True),
        sa.Column("asked_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["offer_id"], ["offers.id"], name=op.f("fk_linkedin_requests_offer_id_offers")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_linkedin_requests")),
    )
    op.drop_column("linkedin_searches", "refusals")


def downgrade() -> None:
    op.add_column(
        "linkedin_searches",
        sa.Column("refusals", sa.Integer(), server_default="0", nullable=False),
    )
    op.drop_table("linkedin_requests")
