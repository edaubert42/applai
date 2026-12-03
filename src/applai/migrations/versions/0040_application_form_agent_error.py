"""The code of the failure of the agent that reads a form in Chrome (form_reader).

Revision ID: 0040
Revises: 0039
"""

import sqlalchemy as sa
from alembic import op

revision = "0040"
down_revision: str | None = "0039"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("form_agent_error", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "form_agent_error")
