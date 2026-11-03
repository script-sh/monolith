"""operators, keys and their partitioned audit (OPERATORS_SPEC A4.1)

Revision ID: b5d2e8f1c7a9
Revises: a3c1d7e9b2f4
Create Date: 2026-11-03 18:00:00.000000

"""

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b5d2e8f1c7a9"
down_revision: str | None = "a3c1d7e9b2f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAINTAIN = r"""
CREATE FUNCTION operator_events_maintain() RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
  month date;
  child text;
  kept_from timestamptz := (now() AT TIME ZONE 'UTC' - interval '365 days') AT TIME ZONE 'UTC';
  existing record;
BEGIN
  FOR step IN 0..2 LOOP
    month := (date_trunc('month', now() AT TIME ZONE 'UTC') + make_interval(months => step))::date;
    child := 'operator_events_' || to_char(month, 'YYYY_MM');
    IF to_regclass(child) IS NULL THEN
      EXECUTE format(
        'CREATE TABLE %I PARTITION OF operator_events FOR VALUES FROM (%L) TO (%L)',
        child,
        month::text || ' 00:00+00',
        (month + interval '1 month')::date::text || ' 00:00+00'
      );
    END IF;
  END LOOP;
  FOR existing IN
    SELECT c.relname AS name FROM pg_inherits i
    JOIN pg_class c ON c.oid = i.inhrelid
    JOIN pg_class p ON p.oid = i.inhparent
    WHERE p.relname = 'operator_events'
  LOOP
    IF existing.name ~ '^operator_events_[0-9]{4}_[0-9]{2}$'
       AND ((to_date(right(existing.name, 7), 'YYYY_MM') + interval '1 month')::date::text || ' 00:00+00')::timestamptz < kept_from
    THEN
      EXECUTE format('DROP TABLE %I', existing.name);
    END IF;
  END LOOP;
END
$$;
"""


def upgrade() -> None:
    op.add_column(
        "workspace_policies",
        sa.Column("operators_frozen", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_table(
        "operators",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("state", sa.String(length=8), nullable=False),
        sa.Column("risk_ceiling", sa.String(length=8), nullable=False),
        sa.Column("capabilities", postgresql.ARRAY(sa.String(length=100)), nullable=True),
        sa.Column("selector", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("playbook_ids", postgresql.ARRAY(sa.Uuid()), nullable=True),
        sa.Column("limits", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "state IN ('active', 'paused', 'revoked')", name=op.f("ck_operators_state")
        ),
        sa.CheckConstraint(
            "risk_ceiling IN ('read', 'propose', 'act')", name=op.f("ck_operators_risk_ceiling")
        ),
        sa.CheckConstraint(
            "(state = 'revoked') = (revoked_at IS NOT NULL)", name=op.f("ck_operators_revoked_state")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_operators_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name=op.f("fk_operators_created_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_operators")),
    )
    op.create_index(
        "uq_operators_live_name",
        "operators",
        ["workspace_id", sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "operator_keys",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("operator_id", sa.Uuid(), nullable=False),
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("prefix", sa.String(length=12), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("length(hash) = 64", name=op.f("ck_operator_keys_hash_is_sha256")),
        sa.ForeignKeyConstraint(
            ["operator_id"],
            ["operators.id"],
            name=op.f("fk_operator_keys_operator_id_operators"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_operator_keys")),
        sa.UniqueConstraint("hash", name=op.f("uq_operator_keys_hash")),
    )
    op.create_index(op.f("ix_operator_keys_operator_id"), "operator_keys", ["operator_id"])
    op.create_table(
        "operator_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("operator_id", sa.Uuid(), nullable=False),
        sa.Column("key_id", sa.Uuid(), nullable=False),
        sa.Column("capability", sa.String(length=100), nullable=False),
        sa.Column("risk", sa.String(length=8), nullable=True),
        sa.Column("outcome", sa.String(length=8), nullable=False),
        sa.Column("code", sa.String(length=40), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "outcome IN ('ok', 'refused', 'failed')", name=op.f("ck_operator_events_outcome")
        ),
        sa.PrimaryKeyConstraint("id", "created_at", name=op.f("pk_operator_events")),
        postgresql_partition_by="RANGE (created_at)",
    )
    op.create_index(
        "ix_operator_events_operator", "operator_events", ["operator_id", sa.text("created_at DESC")]
    )
    op.execute(MAINTAIN)
    op.execute("REVOKE EXECUTE ON FUNCTION operator_events_maintain() FROM PUBLIC")
    runtime = os.environ.get("POSTGRES_USER")
    bind = op.get_bind()
    if runtime and bind.execute(
        sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role AND rolname <> current_user"),
        {"role": runtime},
    ).first():
        role = bind.dialect.identifier_preparer.quote(runtime)
        op.execute(f"GRANT EXECUTE ON FUNCTION operator_events_maintain() TO {role}")
    op.execute("SELECT operator_events_maintain()")


def downgrade() -> None:
    op.execute("DROP FUNCTION operator_events_maintain()")
    op.drop_table("operator_events")
    op.drop_index(op.f("ix_operator_keys_operator_id"), table_name="operator_keys")
    op.drop_table("operator_keys")
    op.drop_index("uq_operators_live_name", table_name="operators")
    op.drop_table("operators")
    op.drop_column("workspace_policies", "operators_frozen")
