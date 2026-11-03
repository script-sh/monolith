"""machine jobs (COMMAND_CHANNEL_SPEC A3.1)

Revision ID: a3c1d7e9b2f4
Revises: dec6a62bff22
Create Date: 2026-11-03 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a3c1d7e9b2f4"
down_revision: str | None = "dec6a62bff22"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "machines", sa.Column("jobs_polled_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_table(
        "jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("machine_id", sa.Uuid(), nullable=False),
        sa.Column("playbook_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("dispatch_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("outcome", sa.String(length=8), nullable=True),
        sa.Column("attempt", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exit_code", sa.SmallInteger(), nullable=True),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("steps", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("steps_rejected", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("log_hash", sa.String(length=64), nullable=True),
        sa.CheckConstraint("kind IN ('apply', 'check')", name=op.f("ck_jobs_kind")),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'finished', 'cancelled', 'expired')",
            name=op.f("ck_jobs_state"),
        ),
        sa.CheckConstraint(
            "outcome IN ('ok', 'failed', 'clean', 'drift')", name=op.f("ck_jobs_outcome")
        ),
        sa.CheckConstraint("attempt BETWEEN 0 AND 2", name=op.f("ck_jobs_attempt")),
        sa.CheckConstraint("exit_code BETWEEN 0 AND 255", name=op.f("ck_jobs_exit_code")),
        sa.CheckConstraint(
            "(state = 'finished') = (outcome IS NOT NULL)",
            name=op.f("ck_jobs_outcome_when_finished"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_jobs_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["machine_id"],
            ["machines.id"],
            name=op.f("fk_jobs_machine_id_machines"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["playbook_id"],
            ["playbooks.id"],
            name=op.f("fk_jobs_playbook_id_playbooks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["playbook_versions.id"],
            name=op.f("fk_jobs_version_id_playbook_versions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_user_id"],
            ["users.id"],
            name=op.f("fk_jobs_requested_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_jobs")),
    )
    op.create_index(
        "uq_jobs_running",
        "jobs",
        ["machine_id"],
        unique=True,
        postgresql_where=sa.text("state = 'running'"),
    )
    op.create_index(
        "uq_jobs_queued",
        "jobs",
        ["machine_id", "playbook_id", "kind"],
        unique=True,
        postgresql_where=sa.text("state = 'queued'"),
    )
    op.create_index(
        "ix_jobs_claim",
        "jobs",
        ["machine_id", "created_at"],
        postgresql_where=sa.text("state = 'queued'"),
    )
    op.create_index(
        "ix_jobs_lease", "jobs", ["lease_until"], postgresql_where=sa.text("state = 'running'")
    )
    op.create_index(
        "ix_jobs_expiry", "jobs", ["expires_at"], postgresql_where=sa.text("state = 'queued'")
    )
    op.create_index("ix_jobs_playbook", "jobs", ["playbook_id", sa.text("created_at DESC")])
    op.create_index("ix_jobs_machine", "jobs", ["machine_id", sa.text("created_at DESC")])
    op.create_index("ix_jobs_dispatch", "jobs", ["dispatch_id"])
    op.create_index("ix_jobs_created", "jobs", ["created_at"])
    op.create_index("ix_jobs_log_hash", "jobs", ["log_hash"])


def downgrade() -> None:
    op.drop_table("jobs")
    op.drop_column("machines", "jobs_polled_at")
