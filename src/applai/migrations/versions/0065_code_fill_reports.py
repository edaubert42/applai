"""Applications: each code fill action's last report, by field (applai.apply.code_fill).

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
    op.add_column("applications", sa.Column("code_fill_reports", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "code_fill_reports")
