"""Applications: why copilot's CV tailoring, started at the click, failed; cleared on success
(applai.pipeline.cv_tailoring).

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
    op.add_column("applications", sa.Column("cv_error", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "cv_error")
