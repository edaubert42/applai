"""Watch: a LinkedIn search the public page refuses runs with the candidate's account (#1423).

Revision ID: 0077
Revises: 0076
"""

import sqlalchemy as sa
from alembic import op

revision = "0077"
down_revision: str | None = "0076"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "linkedin_searches",
        sa.Column("refusals", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column("linkedin_searches", sa.Column("account_error", sa.String(), nullable=True))
    with op.batch_alter_table("linkedin_reads") as batch:
        batch.alter_column("offer_id", existing_type=sa.Integer(), nullable=True)


def downgrade() -> None:
    # A search has no offer to point to before this revision.
    op.execute("DELETE FROM linkedin_reads WHERE offer_id IS NULL")
    with op.batch_alter_table("linkedin_reads") as batch:
        batch.alter_column("offer_id", existing_type=sa.Integer(), nullable=False)
    op.drop_column("linkedin_searches", "account_error")
    op.drop_column("linkedin_searches", "refusals")
