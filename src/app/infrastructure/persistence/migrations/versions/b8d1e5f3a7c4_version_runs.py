"""version runs

Revision ID: b8d1e5f3a7c4
Revises: a3f6c8e1d2b9
Create Date: 2026-10-30 23:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "b8d1e5f3a7c4"
down_revision: str | None = "a3f6c8e1d2b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """`RUN_HISTORY_SPEC.md` H10. Cascades with the version; indexed for "the latest runs of these
    versions", which is the only read."""
    op.create_table(
        "version_runs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("step", sa.SmallInteger(), nullable=False),
        sa.Column("total", sa.SmallInteger(), nullable=False),
        sa.Column("exit_code", sa.SmallInteger(), nullable=False),
        sa.Column("seconds", sa.BigInteger(), nullable=False),
        sa.Column("os", sa.String(length=64), nullable=True),
        sa.Column("client_ip", postgresql.INET(), nullable=True),
        sa.Column(
            "reported_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("status IN ('ok', 'failed')", name=op.f("ck_version_runs_status_known")),
        sa.CheckConstraint(
            "step >= 0 AND step <= total", name=op.f("ck_version_runs_step_within_total")
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["playbook_versions.id"],
            name=op.f("fk_version_runs_version_id_playbook_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_version_runs")),
    )
    op.create_index(
        "ix_version_runs_version_id_reported_at",
        "version_runs",
        ["version_id", "reported_at"],
        unique=False,
    )


def downgrade() -> None:
    """The run history is lost; runs keep working, their reports are refused until re-upgraded."""
    op.drop_index("ix_version_runs_version_id_reported_at", table_name="version_runs")
    op.drop_table("version_runs")
