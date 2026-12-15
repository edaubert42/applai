"""Watch: whether the mail_reply agent read a reply, so one read before its application was sent is
read again.

Revision ID: 0059
Revises: 0058
"""

import sqlalchemy as sa
from alembic import op

revision = "0059"
down_revision: str | None = "0058"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("mails_read", sa.Column("agent_read", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column("mails_read", "agent_read")
