"""Applications: when the extension clicked a sign-in page's Google control, and since when the
copilot tab shows a sign-in page the candidate passes (applai.apply.code_fill, ADR 0020).

Revision ID: 0067
Revises: 0066
"""

import sqlalchemy as sa
from alembic import op

revision = "0067"
down_revision: str | None = "0066"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("copilot_google_at", sa.DateTime(), nullable=True))
    op.add_column("applications", sa.Column("copilot_sign_in_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "copilot_sign_in_at")
    op.drop_column("applications", "copilot_google_at")
