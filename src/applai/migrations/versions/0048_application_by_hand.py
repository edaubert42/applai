"""By hand (« À la main »): when the candidate added the application to apply to it themselves.

Revision ID: 0048
Revises: 0047
"""

import sqlalchemy as sa
from alembic import op

revision = "0048"
down_revision: str | None = "0047"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("by_hand_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "by_hand_at")
