"""Watch: the offers the ATS searches stored before #818 take their company from their URL's slug.

Only theirs (source search_ats): every other offer on an ATS address holds the right company,
which the rule would break on a short slug. What an application sent stays as it was.

Revision ID: 0055
Revises: 0054
"""

import sqlalchemy as sa
from alembic import op

from applai.watch.ats_search import SOURCE, repaired_company

revision = "0055"
down_revision: str | None = "0054"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    connection = op.get_bind()
    offers = connection.execute(
        sa.text("SELECT id, url, company FROM offers WHERE source = :source"), {"source": SOURCE}
    ).fetchall()
    repaired = [
        {"id": id_, "company": company}
        for id_, url, stored in offers
        if (company := repaired_company(url, stored)) != stored
    ]
    if repaired:
        connection.execute(sa.text("UPDATE offers SET company = :company WHERE id = :id"), repaired)


def downgrade() -> None:
    pass  # the wrong companies are not kept: the repaired ones stay
