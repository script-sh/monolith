"""What a protocol 2 agent reports on every beat (MACHINE_INSIGHT_PLAN 2.0-2.1).

Revision ID: c4d8e2a7b1f6
Revises: b3e9a5c1d7f4

Expand only: new nullable or defaulted columns on `machines`; the previous image ignores them.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c4d8e2a7b1f6"
down_revision: str | None = "b3e9a5c1d7f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "machines",
        sa.Column("agent_protocol", sa.SmallInteger(), server_default=sa.text("1"), nullable=False),
    )
    op.add_column("machines", sa.Column("heartbeat_seconds", sa.SmallInteger(), nullable=True))
    op.add_column(
        "machines",
        sa.Column(
            "agent_capabilities",
            postgresql.ARRAY(sa.String(length=32)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    op.add_column("machines", sa.Column("boot_id", sa.String(length=64), nullable=True))
    op.add_column("machines", sa.Column("boot_time", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for column in (
        "boot_time",
        "boot_id",
        "agent_capabilities",
        "heartbeat_seconds",
        "agent_protocol",
    ):
        op.drop_column("machines", column)
