"""Applications: the company contact found in the candidate's mails, and when the last check for one
ended (#1551).

Revision ID: 0090
Revises: 0089
"""

import sqlalchemy as sa
from alembic import op

revision = "0090"
down_revision: str | None = "0089"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("company_contact", sa.JSON(), nullable=True))
    op.add_column(
        "applications", sa.Column("company_contact_checked_at", sa.DateTime(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("applications", "company_contact_checked_at")
    op.drop_column("applications", "company_contact")
