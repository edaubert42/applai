"""Applications: when code followed the form's URL step in the copilot tab, once
(applai.apply.code_fill, #1090).

Revision ID: 0069
Revises: 0068
"""

import sqlalchemy as sa
from alembic import op

revision = "0069"
down_revision: str | None = "0068"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("copilot_step_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "copilot_step_at")
