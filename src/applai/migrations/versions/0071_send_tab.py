"""Applications: the tab the last fill's agent held at final validation, the only one the extension
sends the form in (applai.form.validation.to_send, #1300).

Revision ID: 0071
Revises: 0070
"""

import sqlalchemy as sa
from alembic import op

revision = "0071"
down_revision: str | None = "0070"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("send_tab", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "send_tab")
