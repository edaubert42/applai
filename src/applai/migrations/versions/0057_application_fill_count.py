"""How many fills of an application were stored: Review keeps only the latest's (ADR 0016).

Revision ID: 0057
Revises: 0056
"""

import sqlalchemy as sa
from alembic import op

revision = "0057"
down_revision: str | None = "0056"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "applications",
        sa.Column("fill_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("applications", sa.Column("copilot_send_note", sa.String()))


def downgrade() -> None:
    op.drop_column("applications", "copilot_send_note")
    op.drop_column("applications", "fill_count")
