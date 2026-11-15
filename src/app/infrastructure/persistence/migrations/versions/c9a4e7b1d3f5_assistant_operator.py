"""The assistant operator and its sessions (ASSISTANT1_SPEC 5a).

Revision ID: c9a4e7b1d3f5
Revises: b7e3a1d5c9f2
"""

import os
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "c9a4e7b1d3f5"
down_revision: str | None = "b7e3a1d5c9f2"
branch_labels = None
depends_on = None

GRANTS = Path(__file__).resolve().parents[6] / "docker" / "postgres-init" / "assistant-grants.sql"

PAUSE = r"""
CREATE FUNCTION assistant.pause(p_session uuid, p_reason text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = assistant, pg_temp AS $$
BEGIN
  UPDATE assistant.sessions
  SET state = 'paused', pause_reason = left(p_reason, 40), paused_at_seq = last_seq
  WHERE id = p_session AND state = 'active' AND deleted_at IS NULL;
  RETURN FOUND;
END
$$;
"""

CONTINUE_PAUSED = r"""
CREATE FUNCTION assistant.continue_paused(p_session uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = assistant, pg_temp AS $$
BEGIN
  UPDATE assistant.sessions s
  SET state = 'active', pause_reason = NULL, paused_at_seq = NULL,
      allotment_usd = s.spent_usd + s.grant_usd,
      allotment_tokens = s.spent_input_tokens + s.spent_output_tokens + s.grant_tokens
  WHERE s.id = p_session AND s.state = 'paused' AND s.deleted_at IS NULL
    AND EXISTS (
      SELECT 1 FROM assistant.messages m
      WHERE m.session_id = s.id AND m.role = 'person' AND m.seq > s.paused_at_seq
    );
  RETURN FOUND;
END
$$;
"""

BACKFILL = r"""
WITH created AS (
  INSERT INTO operators (id, workspace_id, kind, name, state, risk_ceiling, limits, created_at,
                         updated_at)
  SELECT gen_random_uuid(), w.id, 'assistant', 'Assistant', 'active', 'propose',
         '{"schema": 1, "calls_per_minute": 60, "max_machines": 20,
           "open_change_requests": 5, "checks_per_day": 50}'::jsonb, now(), now()
  FROM workspaces w
  WHERE w.deleted_at IS NULL
    AND NOT COALESCE((SELECT p.assistant_off FROM workspace_policies p
                      WHERE p.workspace_id = w.id), false)
    AND NOT EXISTS (SELECT 1 FROM operators o
                    WHERE o.workspace_id = w.id AND o.kind = 'assistant' AND o.revoked_at IS NULL)
  RETURNING id, workspace_id
)
INSERT INTO workspace_events (workspace_id, actor_id, action, details, created_at)
SELECT workspace_id, NULL, 'assistant.created', jsonb_build_object('operator_id', id::text), now()
FROM created
"""


def _run_grants() -> None:
    bind = op.get_bind()
    runtime = os.environ.get("POSTGRES_USER")
    if runtime:
        bind.execute(sa.text("SELECT set_config('assistant.app_role', :role, false)"), {"role": runtime})
    bind.exec_driver_sql(GRANTS.read_text())


def upgrade() -> None:
    op.add_column(
        "operators",
        sa.Column("kind", sa.String(length=10), server_default="external", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_operators_kind"), "operators", "kind IN ('external', 'assistant')"
    )
    op.drop_index("uq_operators_live_name", table_name="operators")
    op.create_index(
        "uq_operators_live_name",
        "operators",
        ["workspace_id", sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL AND kind = 'external'"),
    )
    op.create_index(
        "uq_operators_live_assistant",
        "operators",
        ["workspace_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'assistant' AND revoked_at IS NULL"),
    )
    op.add_column(
        "workspace_policies",
        sa.Column("assistant_off", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column("change_requests", sa.Column("requested_for_user_id", sa.BigInteger()))
    op.create_foreign_key(
        op.f("fk_change_requests_requested_for_user_id_users"),
        "change_requests",
        "users",
        ["requested_for_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("operator_events", sa.Column("session_id", sa.Uuid()))

    op.execute("CREATE SCHEMA assistant")
    op.create_table(
        "sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("operator_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column(
            "title_set_by_person", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("state", sa.String(length=10), nullable=False),
        sa.Column("pause_reason", sa.String(length=40), nullable=True),
        sa.Column("paused_at_seq", sa.BigInteger(), nullable=True),
        sa.Column("stop_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seq", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "spent_input_tokens", sa.BigInteger(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "spent_output_tokens", sa.BigInteger(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "spent_usd", sa.Numeric(precision=12, scale=6), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("allotment_usd", sa.Numeric(precision=12, scale=6), nullable=False),
        sa.Column("allotment_tokens", sa.BigInteger(), nullable=False),
        sa.Column("grant_usd", sa.Numeric(precision=12, scale=6), nullable=False),
        sa.Column("grant_tokens", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "last_activity_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "state IN ('active', 'paused', 'ended')", name=op.f("ck_sessions_state")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_sessions_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_sessions_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sessions")),
        schema="assistant",
    )
    op.create_index(
        "ix_sessions_workspace_user_activity",
        "sessions",
        ["workspace_id", "user_id", sa.text("last_activity_at DESC")],
        schema="assistant",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_table(
        "operator_keys",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("operator_id", sa.Uuid(), nullable=False),
        sa.Column("sealed", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_operator_keys_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("workspace_id", name=op.f("pk_operator_keys")),
        schema="assistant",
    )
    op.execute(PAUSE)
    op.execute(CONTINUE_PAUSED)
    _run_grants()
    op.execute(BACKFILL)


def downgrade() -> None:
    op.execute("DROP SCHEMA assistant CASCADE")
    op.execute("DELETE FROM operators WHERE kind = 'assistant'")
    op.drop_column("operator_events", "session_id")
    op.drop_constraint(
        op.f("fk_change_requests_requested_for_user_id_users"), "change_requests", type_="foreignkey"
    )
    op.drop_column("change_requests", "requested_for_user_id")
    op.drop_column("workspace_policies", "assistant_off")
    op.drop_index("uq_operators_live_assistant", table_name="operators")
    op.drop_index("uq_operators_live_name", table_name="operators")
    op.create_index(
        "uq_operators_live_name",
        "operators",
        ["workspace_id", sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.drop_constraint(op.f("ck_operators_kind"), "operators", type_="check")
    op.drop_column("operators", "kind")
