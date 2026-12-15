"""What changed on a machine between scans (MACHINE_INSIGHT_PLAN 9.1).

Revision ID: d8a3b6e9f4c1
Revises: c7f2a5d8e3b9

Expand only: one new table and one nullable column.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d8a3b6e9f4c1"
down_revision: str | None = "c7f2a5d8e3b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "machine_inventories",
        sa.Column("previous_scanned_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "machine_changes",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("machine_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("inventory_hash", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("subject", sa.String(300), nullable=False),
        sa.Column("before", postgresql.JSONB(), nullable=True),
        sa.Column("after", postgresql.JSONB(), nullable=True),
        sa.Column("attribution", sa.String(16), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("version_id", sa.Uuid(), nullable=True),
        sa.Column("approved_by", sa.BigInteger(), nullable=True),
        sa.Column("severity", sa.String(10), nullable=False, server_default="info"),
        sa.CheckConstraint(
            "attribution IN ('managed', 'managed_indirect', 'unmanaged')",
            name="ck_machine_changes_attribution",
        ),
        sa.ForeignKeyConstraint(["machine_id"], ["machines.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "machine_id", "inventory_hash", "kind", "subject", name="uq_machine_changes_scan"
        ),
    )
    op.create_index("ix_machine_changes_machine_at", "machine_changes", ["machine_id", "at"])
    op.create_index("ix_machine_changes_workspace_at", "machine_changes", ["workspace_id", "at"])


def downgrade() -> None:
    op.drop_index("ix_machine_changes_workspace_at", table_name="machine_changes")
    op.drop_index("ix_machine_changes_machine_at", table_name="machine_changes")
    op.drop_table("machine_changes")
    op.drop_column("machine_inventories", "previous_scanned_at")
