"""Watch: each reply of a company read in a mail is kept, starting with the refusals not seen yet
(#1547).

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
    op.create_table(
        "company_replies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("application_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("quote", sa.String(), nullable=False),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.Column("round_id", sa.Integer(), nullable=True),
        sa.Column("seen_at", sa.DateTime(), nullable=True),
        sa.Column("cleared_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["application_id"], ["applications.id"]),
        sa.ForeignKeyConstraint(["round_id"], ["interview_rounds.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_company_replies")),
        sqlite_autoincrement=True,
    )
    op.execute(
        "INSERT INTO company_replies (user_id, application_id, kind, quote, received_at)"
        " SELECT user_id, id, CASE state WHEN 'sent' THEN 'probable_refusal' ELSE 'refusal' END,"
        " refusal_quote, refusal_received_at FROM applications"
        " WHERE refusal_quote IS NOT NULL AND refusal_seen_at IS NULL"
        " AND state IN ('sent', 'refused') ORDER BY refusal_received_at, id"
    )


def downgrade() -> None:
    op.drop_table("company_replies")
