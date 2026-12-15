"""One health snapshot per machine per day (MACHINE_INSIGHT_PLAN 7.2).

Revision ID: c7f2a5d8e3b9
Revises: b6e1c9a4d2f8

Expand only: one new table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c7f2a5d8e3b9"
down_revision: str | None = "b6e1c9a4d2f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "machine_health_daily",
        sa.Column("machine_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("categories", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(["machine_id"], ["machines.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("machine_id", "day"),
    )
    op.create_index(
        "ix_machine_health_daily_workspace_day", "machine_health_daily", ["workspace_id", "day"]
    )


def downgrade() -> None:
    op.drop_index("ix_machine_health_daily_workspace_day", table_name="machine_health_daily")
    op.drop_table("machine_health_daily")
