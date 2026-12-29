"""Applications: the tab the form_reader last read the form in, which the extension keeps locked
once it is read (applai.apply.copilot_take_over, #1455).

Revision ID: 0082
Revises: 0081
"""

import sqlalchemy as sa
from alembic import op

revision = "0082"
down_revision: str | None = "0081"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("read_tab", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "read_tab")
