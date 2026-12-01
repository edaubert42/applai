"""The reasoning effort each agent run used (low, medium, high, xhigh, max).

Revision ID: 0032
Revises: 0031
"""

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision: str | None = "0031"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("effort", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_runs", "effort")
