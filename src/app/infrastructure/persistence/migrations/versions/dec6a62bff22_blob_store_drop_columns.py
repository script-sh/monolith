"""blob store: drop the columns blobs replaced (BLOB_STORE_SPEC R3)

Revision ID: dec6a62bff22
Revises: 41ba4460fb4a
Create Date: 2026-11-02 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "dec6a62bff22"
down_revision: str | None = "41ba4460fb4a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("compiled_scripts", "script")
    op.drop_column("machines", "facts")


def downgrade() -> None:
    op.add_column(
        "machines",
        sa.Column("facts", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column("compiled_scripts", sa.Column("script", sa.Text(), nullable=True))
    op.execute(
        "UPDATE compiled_scripts c SET script = convert_from(b.data, 'UTF8') "
        "FROM blobs b WHERE b.hash = c.content_hash"
    )
    op.execute(
        "UPDATE machines m SET facts = "
        "CAST(convert_from(b.data, 'UTF8') AS jsonb) || COALESCE(m.facts_volatile, '{}'::jsonb) "
        "FROM blobs b WHERE b.hash = m.facts_hash"
    )
