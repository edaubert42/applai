"""When the form_reader agent read the application's form in Chrome: form_filler fills it there.

Revision ID: 0041
Revises: 0040
"""

import sqlalchemy as sa
from alembic import op

revision = "0041"
down_revision: str | None = "0040"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("read_in_chrome_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "read_in_chrome_at")
