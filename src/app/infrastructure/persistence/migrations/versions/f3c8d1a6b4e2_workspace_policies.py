"""workspace policies, link limits and the activity log

Revision ID: f3c8d1a6b4e2
Revises: e6b3a9d2c7f1
Create Date: 2026-10-31 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "f3c8d1a6b4e2"
down_revision: str | None = "e6b3a9d2c7f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """`POLICIES_SPEC.md`. New tables only: no existing row changes meaning, and an absent
    policy or limit is the behaviour every link had before."""
    op.create_table(
        "workspace_policies",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column(
            "denylist",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("analysis_gate", sa.String(length=10), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "analysis_gate IN ('off', 'high', 'critical')",
            name=op.f("ck_workspace_policies_analysis_gate_known"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_workspace_policies_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("workspace_id", name=op.f("pk_workspace_policies")),
    )
    op.create_table(
        "workspace_ip_rules",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("mode", sa.String(length=5), nullable=False),
        sa.Column("cidr", postgresql.CIDR(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("mode IN ('allow', 'deny')", name=op.f("ck_workspace_ip_rules_mode_known")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_workspace_ip_rules_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workspace_ip_rules")),
        sa.UniqueConstraint(
            "workspace_id",
            "mode",
            "cidr",
            name=op.f("uq_workspace_ip_rules_workspace_id_mode_cidr"),
        ),
    )
    op.create_index(
        op.f("ix_workspace_ip_rules_workspace_id"),
        "workspace_ip_rules",
        ["workspace_id"],
        unique=False,
    )
    op.create_table(
        "version_limits",
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("max_pulls", sa.BigInteger(), nullable=True),
        sa.Column("pulls_used", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.CheckConstraint(
            "max_pulls IS NULL OR max_pulls >= 1", name=op.f("ck_version_limits_max_pulls_positive")
        ),
        sa.CheckConstraint(
            "pulls_used >= 0", name=op.f("ck_version_limits_pulls_used_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["playbook_versions.id"],
            name=op.f("fk_version_limits_version_id_playbook_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("version_id", name=op.f("pk_version_limits")),
    )
    op.create_table(
        "version_releases",
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("released_by", sa.BigInteger(), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["playbook_versions.id"],
            name=op.f("fk_version_releases_version_id_playbook_versions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["released_by"],
            ["users.id"],
            name=op.f("fk_version_releases_released_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("version_id", name=op.f("pk_version_releases")),
    )
    op.create_table(
        "workspace_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.BigInteger(), nullable=True),
        sa.Column("action", sa.String(length=40), nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_workspace_events_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_workspace_events_actor_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workspace_events")),
    )
    op.create_index(
        "ix_workspace_events_workspace_id_created_at",
        "workspace_events",
        ["workspace_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_workspace_events_created_at", "workspace_events", ["created_at"], unique=False
    )


def downgrade() -> None:
    """Policies, limits, releases and the log are lost; every link serves as it did before."""
    op.drop_index("ix_workspace_events_created_at", table_name="workspace_events")
    op.drop_index("ix_workspace_events_workspace_id_created_at", table_name="workspace_events")
    op.drop_table("workspace_events")
    op.drop_table("version_releases")
    op.drop_table("version_limits")
    op.drop_index(op.f("ix_workspace_ip_rules_workspace_id"), table_name="workspace_ip_rules")
    op.drop_table("workspace_ip_rules")
    op.drop_table("workspace_policies")
