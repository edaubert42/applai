"""Letter: the offer's street address, and whether a letter's company is very formal.

Revision ID: 0061
Revises: 0060
"""

import sqlalchemy as sa
from alembic import op

revision = "0061"
down_revision: str | None = "0060"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("offers", sa.Column("address", sa.String()))
    op.add_column(
        "draft_answers",
        sa.Column("formal", sa.Boolean(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("draft_answers", "formal")
    op.drop_column("offers", "address")
