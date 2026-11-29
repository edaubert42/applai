"""The fields Filling fills: the form's, with the add-another blocks it plans inserted.

Revision ID: 0028
Revises: 0027
"""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision: str | None = "0027"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("fill_fields", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "fill_fields")
