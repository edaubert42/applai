"""Applications: the variants of an answer drafted on request, by answer, until one is picked
(applai.texts.variants).

Revision ID: 0068
Revises: 0067
"""

import sqlalchemy as sa
from alembic import op

revision = "0068"
down_revision: str | None = "0067"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("answer_variants", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "answer_variants")
