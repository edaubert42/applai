"""Applications: the facts found about the company, and when they were read (#1494).

Revision ID: 0081
Revises: 0080
"""

import sqlalchemy as sa
from alembic import op

revision = "0081"
down_revision: str | None = "0080"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("company_facts", sa.JSON(), nullable=True))
    op.add_column("applications", sa.Column("company_facts_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "company_facts_at")
    op.drop_column("applications", "company_facts")
