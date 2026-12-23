"""Applications: when the candidate took over, in its tab, a form an agent filled
(applai.apply.copilot_take_over, #1380).

Revision ID: 0073
Revises: 0072
"""

import sqlalchemy as sa
from alembic import op

revision = "0073"
down_revision: str | None = "0072"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("copilot_taken_over_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "copilot_taken_over_at")
