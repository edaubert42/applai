"""Writing rules kept from candidate remarks on drafted texts.

Revision ID: 0030
Revises: 0029
"""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision: str | None = "0029"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "writing_rules",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("application_id", sa.Integer(), nullable=False),
        sa.Column("passage", sa.String(), nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_writing_rules_application_id_applications"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_writing_rules")),
    )
    op.create_index(op.f("ix_writing_rules_application_id"), "writing_rules", ["application_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_writing_rules_application_id"), table_name="writing_rules")
    op.drop_table("writing_rules")
