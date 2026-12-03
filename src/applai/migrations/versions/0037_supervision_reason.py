"""Why the supervisor acted, in its agent's words or the refusal's, and on what part of it.

Revision ID: 0037
Revises: 0036
"""

import sqlalchemy as sa
from alembic import op

revision = "0037"
down_revision: str | None = "0036"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("supervisions", sa.Column("reason", sa.String(), nullable=True))
    op.add_column("supervisions", sa.Column("target", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("supervisions", "target")
    op.drop_column("supervisions", "reason")
