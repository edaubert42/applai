"""The fields the candidate changed in the tab before the extension sent the form, and whether
the tab could be read at the send.

Revision ID: 0042
Revises: 0041
"""

import sqlalchemy as sa
from alembic import op

revision = "0042"
down_revision: str | None = "0041"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "send_corrections",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("application_id", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("filled", sa.String(), nullable=False),
        sa.Column("sent", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_send_corrections_application_id_applications"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_send_corrections")),
    )
    op.create_index(
        op.f("ix_send_corrections_application_id"), "send_corrections", ["application_id"]
    )
    op.add_column("applications", sa.Column("send_read_error", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "send_read_error")
    op.drop_index(op.f("ix_send_corrections_application_id"), table_name="send_corrections")
    op.drop_table("send_corrections")
