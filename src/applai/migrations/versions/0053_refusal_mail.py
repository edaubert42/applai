"""Watch: a mail read is an alert or a reply; a refusal read in a reply is kept on its application.

Revision ID: 0053
Revises: 0052
"""

import sqlalchemy as sa
from alembic import op

revision = "0053"
down_revision: str | None = "0052"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "mails_read", sa.Column("kind", sa.String(), nullable=False, server_default="alert")
    )
    op.add_column("applications", sa.Column("refusal_quote", sa.String(), nullable=True))
    op.add_column("applications", sa.Column("refusal_received_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "refusal_received_at")
    op.drop_column("applications", "refusal_quote")
    op.drop_column("mails_read", "kind")
