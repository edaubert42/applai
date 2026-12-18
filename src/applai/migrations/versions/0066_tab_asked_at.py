"""Applications: when « Intéressé » asked the extension for a tab to fill it as copilot
(applai.apply.copilot_tab); none for every application accepted before.

Revision ID: 0066
Revises: 0065
"""

import sqlalchemy as sa
from alembic import op

revision = "0066"
down_revision: str | None = "0065"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("tab_asked_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "tab_asked_at")
