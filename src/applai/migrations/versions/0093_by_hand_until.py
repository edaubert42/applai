"""Applications: until when one was by hand, once the candidate resumed it
(applai.apply.by_hand.hand_over, #1538), and the contract of the CV they checked then.

Revision ID: 0093
Revises: 0092
"""

import sqlalchemy as sa
from alembic import op

revision = "0093"
down_revision: str | None = "0092"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("by_hand_until", sa.DateTime(), nullable=True))
    op.add_column("applications", sa.Column("cv_contract", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "cv_contract")
    op.drop_column("applications", "by_hand_until")
