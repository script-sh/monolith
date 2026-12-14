"""Recommendations per machine and the dismissals that silence them (MACHINE_INSIGHT_PLAN 6.3).

Revision ID: b6e1c9a4d2f8
Revises: a4d8e2f6b1c7

Expand only: two new tables.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b6e1c9a4d2f8"
down_revision: str | None = "a4d8e2f6b1c7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "machine_recommendations",
        sa.Column("machine_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("rule", sa.String(32), nullable=False),
        sa.Column("subject", sa.String(200), nullable=False),
        sa.Column("grp", sa.String(16), nullable=False),
        sa.Column("confidence", sa.String(8), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=False),
        sa.Column("step", postgresql.JSONB(), nullable=True),
        sa.Column("saves_mb", sa.Integer(), nullable=True),
        sa.Column("evidence_key", sa.String(64), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["machine_id"], ["machines.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("machine_id", "rule", "subject"),
    )
    op.create_index(
        "ix_machine_recommendations_workspace_rule",
        "machine_recommendations",
        ["workspace_id", "rule"],
    )
    op.create_table(
        "recommendation_dismissals",
        sa.Column("machine_id", sa.Uuid(), nullable=False),
        sa.Column("rule", sa.String(32), nullable=False),
        sa.Column("subject", sa.String(200), nullable=False),
        sa.Column("evidence_key", sa.String(64), nullable=False),
        sa.Column("dismissed_by", sa.BigInteger(), nullable=True),
        sa.Column("reason", sa.String(500), nullable=True),
        sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["machine_id"], ["machines.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("machine_id", "rule", "subject"),
    )


def downgrade() -> None:
    op.drop_table("recommendation_dismissals")
    op.drop_index("ix_machine_recommendations_workspace_rule", table_name="machine_recommendations")
    op.drop_table("machine_recommendations")
