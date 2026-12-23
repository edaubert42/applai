"""Applications: when the company first wrote to the candidate about it (#1391).

Revision ID: 0074
Revises: 0073
"""

import sqlalchemy as sa
from alembic import op

revision = "0074"
down_revision: str | None = "0073"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("exchange_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "exchange_at")
