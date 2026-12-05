"""The sentence a form_reader run with an error wrote about the page it saw, for the row.

Revision ID: 0043
Revises: 0042
"""

import sqlalchemy as sa
from alembic import op

revision = "0043"
down_revision: str | None = "0042"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("form_agent_reason", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "form_agent_reason")
