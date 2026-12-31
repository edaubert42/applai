"""Applications: when the candidate asked, from applAI, for the tab of an unfinished one
(applai.apply.copilot_tab, #1537).

Revision ID: 0092
Revises: 0091
"""

import sqlalchemy as sa
from alembic import op

revision = "0092"
down_revision: str | None = "0091"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("resume_asked_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "resume_asked_at")
