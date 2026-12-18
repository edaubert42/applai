"""Applications: the form read by code in a copilot tab, what each action reported, Google sign-in.

Revision ID: 0065
Revises: 0064
"""

import sqlalchemy as sa
from alembic import op

revision = "0065"
down_revision: str | None = "0064"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("code_read_at", sa.DateTime(), nullable=True))
    op.add_column("applications", sa.Column("code_reports", sa.JSON(), nullable=True))
    op.add_column("applications", sa.Column("google_sign_in", sa.Boolean(), nullable=True))


def downgrade() -> None:
    for column in ("google_sign_in", "code_reports", "code_read_at"):
        op.drop_column("applications", column)
