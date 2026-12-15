"""Sent outside applAI: the SHA-256 of each file applai check passed, which applai sent keeps.

Revision ID: 0058
Revises: 0057
"""

import sqlalchemy as sa
from alembic import op

revision = "0058"
down_revision: str | None = "0057"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("checked_files", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "checked_files")
