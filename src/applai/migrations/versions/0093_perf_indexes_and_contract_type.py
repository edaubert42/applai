"""Performance: store normalized contract_type on offers and add indexes for the list and
services queries.

Revision ID: 0093
Revises: 0092
"""

import sqlalchemy as sa
from alembic import op

from applai.models.contract import offer_contract_type

revision = "0093"
down_revision: str | None = "0092"
branch_labels: str | None = None
depends_on: str | None = None

_INDEXES: tuple[tuple[str, str, list[str]], ...] = (
    ("ix_offers_user_state", "offers", ["user_id", "state"]),
    ("ix_offers_user_created", "offers", ["user_id", "created_at"]),
    ("ix_offers_reread_requested_at", "offers", ["reread_requested_at"]),
    ("ix_applications_user_state", "applications", ["user_id", "state"]),
    ("ix_state_changes_application_id", "state_changes", ["application_id"]),
    ("ix_state_changes_user_states", "state_changes", ["user_id", "from_state", "to_state"]),
    ("ix_agent_runs_user_agent_started", "agent_runs", ["user_id", "agent", "started_at"]),
    ("ix_labels_user_level_decision", "labels", ["user_id", "level", "decision"]),
    ("ix_labels_application_id", "labels", ["application_id"]),
    ("ix_mails_read_user_kind_sender", "mails_read", ["user_id", "kind", "sender"]),
    ("ix_mails_read_user_read_at", "mails_read", ["user_id", "read_at"]),
    ("ix_scans_user_started", "scans", ["user_id", "started_at"]),
    ("ix_company_replies_user_cleared", "company_replies", ["user_id", "cleared_at"]),
)


def upgrade() -> None:
    op.add_column("offers", sa.Column("contract_type", sa.String(), nullable=True))
    connection = op.get_bind()
    rows = connection.execute(
        sa.text("SELECT id, title, contract, description FROM offers")
    ).fetchall()
    updates = [
        {"id": offer_id, "ct": offer_contract_type(title, contract, description)}
        for offer_id, title, contract, description in rows
    ]
    if updates:
        connection.execute(
            sa.text("UPDATE offers SET contract_type = :ct WHERE id = :id"),
            updates,
        )
    for name, table, columns in _INDEXES:
        op.create_index(name, table, columns)


def downgrade() -> None:
    for name, table, _ in reversed(_INDEXES):
        op.drop_index(name, table_name=table)
    op.drop_column("offers", "contract_type")
