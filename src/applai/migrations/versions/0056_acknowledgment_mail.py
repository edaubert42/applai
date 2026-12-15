"""Watch: when the company acknowledged receipt of an application, read in a reply mail.

Revision ID: 0056
Revises: 0055
"""

import sqlalchemy as sa
from alembic import op

revision = "0056"
down_revision: str | None = "0055"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("acknowledged_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "acknowledged_at")
