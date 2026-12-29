"""Applications: the tab the form_reader last read the form in, which the extension keeps locked
once it is read (applai.apply.copilot_take_over, #1455).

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
    op.add_column("applications", sa.Column("read_tab", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "read_tab")
