"""Teams, and the tables organisations will use (ORGANIZATIONS_SPEC r5 §7).

Revision ID: b3e9a5c1d7f4
Revises: d5a1f7c3e9b2

`workspaces.kind` 'organization' becomes 'team'. No organisation exists afterwards: every former
organisation is a standalone team with the same members, providers and references. The downgrade
refuses while an organisation exists; ORGANIZATIONS_SPEC r5 §7.3 removes them first.
"""

import os
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "b3e9a5c1d7f4"
down_revision: str | None = "d5a1f7c3e9b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GRANTS = Path(__file__).resolve().parents[6] / "docker" / "postgres-init" / "app-grants.sql"
PRUNE_SIGNATURE = "prune_organization_events(timestamptz, integer)"

PRUNE_ORGANIZATION_EVENTS = r"""
CREATE FUNCTION prune_organization_events(p_cutoff timestamptz, p_limit integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  removed integer;
BEGIN
  DELETE FROM organization_events WHERE id IN (
    SELECT id FROM organization_events
    WHERE created_at < least(p_cutoff, now() - interval '365 days')
    ORDER BY created_at LIMIT greatest(p_limit, 1)
  );
  GET DIAGNOSTICS removed = ROW_COUNT;
  RETURN removed;
END
$$;
"""


def _apply_grants() -> None:
    bind = op.get_bind()
    runtime = os.environ.get("POSTGRES_USER")
    if runtime:
        bind.execute(sa.text("SELECT set_config('app.role', :role, false)"), {"role": runtime})
        bind.exec_driver_sql(GRANTS.read_text())


def _create_organization_tables() -> None:
    op.create_table(
        "organizations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organizations")),
    )
    op.create_table(
        "organization_members",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "role IN ('owner', 'admin', 'member')", name=op.f("ck_organization_members_role")
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_organization_members_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_organization_members_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("organization_id", "user_id", name=op.f("pk_organization_members")),
    )
    op.create_index("ix_organization_members_user_id", "organization_members", ["user_id"])
    op.create_table(
        "organization_invitations",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(70), nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("team_role", sa.String(10), nullable=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("invited_by", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "role IN ('admin', 'member')", name=op.f("ck_organization_invitations_role")
        ),
        sa.CheckConstraint(
            "team_role IN ('admin', 'editor', 'viewer')",
            name=op.f("ck_organization_invitations_team_role_known"),
        ),
        sa.CheckConstraint(
            "team_id IS NULL OR team_role IS NOT NULL",
            name=op.f("ck_organization_invitations_team_role"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_organization_invitations_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["workspaces.id"],
            name=op.f("fk_organization_invitations_team_id_workspaces"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["invited_by"],
            ["users.id"],
            name=op.f("fk_organization_invitations_invited_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organization_invitations")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_organization_invitations_token_hash")),
    )
    op.create_index(
        "uq_organization_invitations_pending",
        "organization_invitations",
        ["organization_id", "email"],
        unique=True,
        postgresql_where=sa.text("accepted_at IS NULL AND revoked_at IS NULL"),
    )
    op.create_table(
        "organization_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.BigInteger(), nullable=True),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column(
            "details",
            sa.dialects.postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_organization_events_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_organization_events_actor_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organization_events")),
    )
    op.create_index(
        "ix_organization_events_organization_id_created_at",
        "organization_events",
        ["organization_id", "created_at"],
    )
    op.create_index("ix_organization_events_created_at", "organization_events", ["created_at"])


def upgrade() -> None:
    _create_organization_tables()
    op.execute(PRUNE_ORGANIZATION_EVENTS)
    op.execute(f"REVOKE ALL ON FUNCTION {PRUNE_SIGNATURE} FROM PUBLIC")

    op.add_column("users", sa.Column("onboarding_intent", sa.String(10), nullable=True))
    op.create_check_constraint(
        op.f("ck_users_onboarding_intent"),
        "users",
        "onboarding_intent IN ('solo', 'team', 'company')",
    )

    op.drop_constraint(op.f("ck_workspaces_kind"), "workspaces", type_="check")
    op.execute("UPDATE workspaces SET kind = 'team' WHERE kind = 'organization'")
    op.create_check_constraint(op.f("ck_workspaces_kind"), "workspaces", "kind IN ('personal', 'team')")
    op.add_column("workspaces", sa.Column("organization_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_workspaces_organization_id_organizations"),
        "workspaces",
        "organizations",
        ["organization_id"],
        ["id"],
        ondelete="NO ACTION",
    )
    op.create_index("ix_workspaces_organization_id", "workspaces", ["organization_id"])
    op.create_check_constraint(
        op.f("ck_workspaces_organization_team"), "workspaces", "organization_id IS NULL OR kind = 'team'"
    )

    op.add_column("ai_providers", sa.Column("organization_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_ai_providers_organization_id_organizations"),
        "ai_providers",
        "organizations",
        ["organization_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_ai_providers_organization_id", "ai_providers", ["organization_id"])
    op.create_unique_constraint(
        op.f("uq_ai_providers_organization_name"), "ai_providers", ["organization_id", "name"]
    )
    op.alter_column("ai_providers", "workspace_id", nullable=True)
    op.create_check_constraint(
        op.f("ck_ai_providers_one_owner"), "ai_providers", "num_nonnulls(workspace_id, organization_id) = 1"
    )

    for table in ("ai_assignments", "ai_chat_models"):
        name = f"fk_{table}_provider_id_ai_providers"
        op.drop_constraint(op.f(name), table, type_="foreignkey")
        op.create_foreign_key(
            op.f(name), table, "ai_providers", ["provider_id"], ["id"], ondelete="NO ACTION"
        )
    op.drop_constraint(op.f("uq_ai_providers_id_workspace"), "ai_providers", type_="unique")

    op.add_column("ai_usage", sa.Column("organization_id", sa.Uuid(), nullable=True))
    op.alter_column("ai_usage", "workspace_id", nullable=True)
    op.create_check_constraint(
        op.f("ck_ai_usage_owner"), "ai_usage", "num_nonnulls(workspace_id, organization_id) >= 1"
    )

    _apply_grants()


def downgrade() -> None:
    op.execute(
        "DO $guard$ BEGIN IF EXISTS (SELECT 1 FROM organizations) THEN "
        "RAISE EXCEPTION 'organizations exist: remove them first (ORGANIZATIONS_SPEC r5 7.3)'; "
        "END IF; END $guard$"
    )
    op.drop_constraint(op.f("ck_ai_usage_owner"), "ai_usage", type_="check")
    op.execute("DELETE FROM ai_usage WHERE workspace_id IS NULL")
    op.alter_column("ai_usage", "workspace_id", nullable=False)
    op.drop_column("ai_usage", "organization_id")

    op.create_unique_constraint(
        op.f("uq_ai_providers_id_workspace"), "ai_providers", ["id", "workspace_id"]
    )
    for table in ("ai_assignments", "ai_chat_models"):
        name = f"fk_{table}_provider_id_ai_providers"
        op.drop_constraint(op.f(name), table, type_="foreignkey")
        ondelete = "NO ACTION" if table == "ai_assignments" else None
        op.create_foreign_key(
            op.f(name),
            table,
            "ai_providers",
            ["provider_id", "workspace_id"],
            ["id", "workspace_id"],
            ondelete=ondelete,
        )

    op.drop_constraint(op.f("ck_ai_providers_one_owner"), "ai_providers", type_="check")
    op.alter_column("ai_providers", "workspace_id", nullable=False)
    op.drop_constraint(op.f("uq_ai_providers_organization_name"), "ai_providers", type_="unique")
    op.drop_index("ix_ai_providers_organization_id", table_name="ai_providers")
    op.drop_constraint(op.f("fk_ai_providers_organization_id_organizations"), "ai_providers", type_="foreignkey"
    )
    op.drop_column("ai_providers", "organization_id")

    op.drop_constraint(op.f("ck_workspaces_organization_team"), "workspaces", type_="check")
    op.drop_index("ix_workspaces_organization_id", table_name="workspaces")
    op.drop_constraint(op.f("fk_workspaces_organization_id_organizations"), "workspaces", type_="foreignkey")
    op.drop_column("workspaces", "organization_id")
    op.drop_constraint(op.f("ck_workspaces_kind"), "workspaces", type_="check")
    op.execute("UPDATE workspaces SET kind = 'organization' WHERE kind = 'team'")
    op.create_check_constraint(op.f("ck_workspaces_kind"), "workspaces", "kind IN ('personal', 'organization')")

    op.drop_constraint(op.f("ck_users_onboarding_intent"), "users", type_="check")
    op.drop_column("users", "onboarding_intent")

    op.execute(f"DROP FUNCTION {PRUNE_SIGNATURE}")
    op.drop_table("organization_events")
    op.drop_table("organization_invitations")
    op.drop_table("organization_members")
    op.drop_table("organizations")
