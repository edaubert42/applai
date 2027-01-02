"""Offers: the day an old workflow offer's Notion row says it was sent
(applai.watch.notion.sync_notion); the next scan fills it.

Revision ID: 0095
Revises: 0094
"""

import sqlalchemy as sa
from alembic import op

revision = "0095"
down_revision: str | None = "0094"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("offers", sa.Column("notion_sent_on", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("offers", "notion_sent_on")
