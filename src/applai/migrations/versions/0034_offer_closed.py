"""When an offer's page was last checked for being closed, and when it was found closed.

Revision ID: 0034
Revises: 0033
"""

import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision: str | None = "0033"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("offers", sa.Column("closed_checked_at", sa.DateTime(), nullable=True))
    op.add_column("offers", sa.Column("closed_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("offers", "closed_at")
    op.drop_column("offers", "closed_checked_at")
