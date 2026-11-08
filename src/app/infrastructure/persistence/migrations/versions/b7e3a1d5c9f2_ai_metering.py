"""Budgets, reservations and the partitioned usage ledger (AI_PROVIDERS_SPEC 4c).

Revision ID: b7e3a1d5c9f2
Revises: a4d9e2c6b8f1
"""

import os

import sqlalchemy as sa
from alembic import op

revision: str = "b7e3a1d5c9f2"
down_revision: str | None = "a4d9e2c6b8f1"
branch_labels = None
depends_on = None

MAINTAIN = r"""
CREATE FUNCTION ai_usage_maintain() RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
  month date;
  child text;
  kept_from timestamptz := (now() AT TIME ZONE 'UTC' - interval '365 days') AT TIME ZONE 'UTC';
  existing record;
BEGIN
  FOR step IN 0..3 LOOP
    month := (date_trunc('month', now() AT TIME ZONE 'UTC') + make_interval(months => step))::date;
    child := 'ai_usage_' || to_char(month, 'YYYY_MM');
    IF to_regclass(child) IS NULL THEN
      EXECUTE format(
        'CREATE TABLE %I PARTITION OF ai_usage FOR VALUES FROM (%L) TO (%L)',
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
    WHERE p.relname = 'ai_usage'
  LOOP
    IF existing.name ~ '^ai_usage_[0-9]{4}_[0-9]{2}$'
       AND ((to_date(right(existing.name, 7), 'YYYY_MM') + interval '1 month')::date::text || ' 00:00+00')::timestamptz < kept_from
    THEN
      EXECUTE format('DROP TABLE %I', existing.name);
    END IF;
  END LOOP;
END
$$;
"""


def upgrade() -> None:
    op.create_table(
        "ai_budgets",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("monthly_usd", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("daily_usd", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "monthly_usd IS NOT NULL OR daily_usd IS NOT NULL",
            name=op.f("ck_ai_budgets_one_period_present"),
        ),
        sa.CheckConstraint("monthly_usd > 0", name=op.f("ck_ai_budgets_monthly_positive")),
        sa.CheckConstraint("daily_usd > 0", name=op.f("ck_ai_budgets_daily_positive")),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_ai_budgets_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_ai_budgets_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("workspace_id", name=op.f("pk_ai_budgets")),
    )
    op.create_table(
        "ai_reservations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("amount_usd", sa.Numeric(precision=12, scale=6), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("purpose", sa.String(length=10), nullable=False),
        sa.Column("provider_id", sa.Uuid(), nullable=True),
        sa.Column("provider_kind", sa.String(length=20), nullable=True),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=True),
        sa.Column("operator_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_reservations")),
    )
    op.create_index(
        "ix_ai_reservations_workspace_expires", "ai_reservations", ["workspace_id", "expires_at"]
    )
    op.create_table(
        "ai_usage",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(length=10), nullable=False),
        sa.Column("source", sa.String(length=10), nullable=False),
        sa.Column("provider_id", sa.Uuid(), nullable=True),
        sa.Column("provider_kind", sa.String(length=20), nullable=True),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=True),
        sa.Column("operator_id", sa.Uuid(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("cost_estimated", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("outcome", sa.String(length=24), nullable=False),
        sa.CheckConstraint(
            "purpose IN ('generate', 'explain', 'analyze', 'agent', 'test')",
            name=op.f("ck_ai_usage_purpose_known"),
        ),
        sa.CheckConstraint(
            "source IN ('workspace', 'platform')", name=op.f("ck_ai_usage_source_known")
        ),
        sa.PrimaryKeyConstraint("id", "at", name=op.f("pk_ai_usage")),
        postgresql_partition_by="RANGE (at)",
    )
    op.create_index("ix_ai_usage_workspace_at", "ai_usage", ["workspace_id", "at"])
    op.execute(MAINTAIN)
    op.execute("REVOKE EXECUTE ON FUNCTION ai_usage_maintain() FROM PUBLIC")
    runtime = os.environ.get("POSTGRES_USER")
    bind = op.get_bind()
    if runtime and bind.execute(
        sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role AND rolname <> current_user"),
        {"role": runtime},
    ).first():
        role = bind.dialect.identifier_preparer.quote(runtime)
        op.execute(f"GRANT EXECUTE ON FUNCTION ai_usage_maintain() TO {role}")
    op.execute("SELECT ai_usage_maintain()")


def downgrade() -> None:
    op.execute("DROP FUNCTION ai_usage_maintain()")
    op.drop_table("ai_usage")
    op.drop_index("ix_ai_reservations_workspace_expires", table_name="ai_reservations")
    op.drop_table("ai_reservations")
    op.drop_table("ai_budgets")
