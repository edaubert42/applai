"""Applications: the date of the CV card LinkedIn selected, when it is not the fill's day.

Revision ID: 0064
Revises: 0063
"""

import sqlalchemy as sa
from alembic import op

revision = "0064"
down_revision: str | None = "0063"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("fill_cv_date", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "fill_cv_date")
