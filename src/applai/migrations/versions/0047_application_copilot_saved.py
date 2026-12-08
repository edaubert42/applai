"""Copilot (ADR 0014): the form's values the extension saved from the candidate's tab.

Revision ID: 0047
Revises: 0046
"""

import sqlalchemy as sa
from alembic import op

revision = "0047"
down_revision: str | None = "0046"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("copilot_saved", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "copilot_saved")
