"""The assistant's security findings (B5): provenance, machine reads, a per-person cap.

Expand only: two nullable columns and one with a default, so the previous image runs unchanged
(it names none of them). `operator_events` is partitioned; the column reaches every partition.
Rolled back by the downgrade - the provenance and machine reads are lost, and the cap falls back
to no cap on the previous image.

Revision ID: a9c4e2f7b1d3
Revises: f3b7d1a9c5e2
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a9c4e2f7b1d3"
down_revision: str | None = "f3b7d1a9c5e2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "change_requests",
        sa.Column("provenance", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "operator_events",
        sa.Column("machine_ids", postgresql.ARRAY(sa.Uuid()), nullable=True),
    )
    op.add_column(
        "workspace_policies",
        sa.Column(
            "assistant_person_daily_usd",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("5.00"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("workspace_policies", "assistant_person_daily_usd")
    op.drop_column("operator_events", "machine_ids")
    op.drop_column("change_requests", "provenance")
