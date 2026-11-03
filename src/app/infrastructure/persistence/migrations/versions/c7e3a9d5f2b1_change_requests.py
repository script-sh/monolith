"""change requests and operator-requested jobs (CHANGE_REQUESTS_SPEC A4.2)

Revision ID: c7e3a9d5f2b1
Revises: b5d2e8f1c7a9
Create Date: 2026-11-03 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c7e3a9d5f2b1"
down_revision: str | None = "b5d2e8f1c7a9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "change_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("operator_id", sa.Uuid(), nullable=False),
        sa.Column("playbook_id", sa.Uuid(), nullable=False),
        sa.Column("base_version_id", sa.Uuid(), nullable=False),
        sa.Column("restored_from_version_id", sa.Uuid(), nullable=True),
        sa.Column("steps", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("rollout", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("rationale", sa.String(length=2000), nullable=False),
        sa.Column("state", sa.String(length=12), nullable=False),
        sa.Column("superseded_by", sa.Uuid(), nullable=True),
        sa.Column("decided_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("version_id", sa.Uuid(), nullable=True),
        sa.Column("rollout_state", sa.String(length=12), nullable=False),
        sa.Column("rollout_reason", sa.String(length=200), nullable=True),
        sa.Column("dispatch_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'approved', 'rejected', 'withdrawn', 'superseded')",
            name=op.f("ck_change_requests_state"),
        ),
        sa.CheckConstraint(
            "rollout_state IN ('none', 'waiting', 'dispatched', 'cancelled', 'failed')",
            name=op.f("ck_change_requests_rollout_state"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_change_requests_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["operator_id"],
            ["operators.id"],
            name=op.f("fk_change_requests_operator_id_operators"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["playbook_id"],
            ["playbooks.id"],
            name=op.f("fk_change_requests_playbook_id_playbooks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["base_version_id"],
            ["playbook_versions.id"],
            name=op.f("fk_change_requests_base_version_id_playbook_versions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["restored_from_version_id"],
            ["playbook_versions.id"],
            name=op.f("fk_change_requests_restored_from_version_id_playbook_versions"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by"],
            ["change_requests.id"],
            name=op.f("fk_change_requests_superseded_by_change_requests"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by_user_id"],
            ["users.id"],
            name=op.f("fk_change_requests_decided_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["playbook_versions.id"],
            name=op.f("fk_change_requests_version_id_playbook_versions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_change_requests")),
    )
    op.create_index(
        "ix_change_requests_workspace",
        "change_requests",
        ["workspace_id", "state", sa.text("created_at DESC")],
    )
    op.create_index("ix_change_requests_operator", "change_requests", ["operator_id", "state"])
    op.create_index(
        "ix_change_requests_waiting",
        "change_requests",
        ["version_id"],
        postgresql_where=sa.text("rollout_state = 'waiting'"),
    )
    op.add_column("jobs", sa.Column("requested_by_operator_id", sa.Uuid(), nullable=True))
    op.add_column("jobs", sa.Column("change_request_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_jobs_requested_by_operator_id_operators"),
        "jobs",
        "operators",
        ["requested_by_operator_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_jobs_change_request_id_change_requests"),
        "jobs",
        "change_requests",
        ["change_request_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        op.f("ck_jobs_one_requester"),
        "jobs",
        "num_nonnulls(requested_by_user_id, requested_by_operator_id) <= 1",
    )
    op.create_index("ix_jobs_operator", "jobs", ["requested_by_operator_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_jobs_operator", table_name="jobs")
    op.drop_constraint(op.f("ck_jobs_one_requester"), "jobs", type_="check")
    op.drop_constraint(op.f("fk_jobs_change_request_id_change_requests"), "jobs", type_="foreignkey")
    op.drop_constraint(
        op.f("fk_jobs_requested_by_operator_id_operators"), "jobs", type_="foreignkey"
    )
    op.drop_column("jobs", "change_request_id")
    op.drop_column("jobs", "requested_by_operator_id")
    op.drop_table("change_requests")
