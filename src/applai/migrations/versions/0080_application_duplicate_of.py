"""Applications: the application a duplicate was dropped for, their form being one (#1456).

Revision ID: 0080
Revises: 0079
"""

import sqlalchemy as sa
from alembic import op

revision = "0080"
down_revision: str | None = "0079"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # No foreign key: dropping one here would rebuild the table others reference.
    op.add_column("applications", sa.Column("duplicate_of_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "duplicate_of_id")
