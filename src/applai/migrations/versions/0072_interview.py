"""Applications: when the candidate recorded an interview.

Revision ID: 0072
Revises: 0071
"""

import sqlalchemy as sa
from alembic import op

revision = "0072"
down_revision: str | None = "0071"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("interview_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "interview_at")
