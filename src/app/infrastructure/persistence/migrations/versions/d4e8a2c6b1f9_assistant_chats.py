"""Chats: the partitioned message log, its row-level security and the wake-up queue (ASSISTANT1_SPEC 5b).

Revision ID: d4e8a2c6b1f9
Revises: c9a4e7b1d3f5
"""

import os
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d4e8a2c6b1f9"
down_revision: str | None = "c9a4e7b1d3f5"
branch_labels = None
depends_on = None

GRANTS = Path(__file__).resolve().parents[6] / "docker" / "postgres-init" / "assistant-grants.sql"

MAINTAIN = r"""
CREATE FUNCTION assistant.messages_maintain() RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = assistant, pg_temp AS $$
DECLARE
  month date;
  child text;
  kept_from timestamptz := now() - interval '90 days';
  existing record;
BEGIN
  FOR step IN 0..2 LOOP
    month := (date_trunc('month', now() AT TIME ZONE 'UTC') + make_interval(months => step))::date;
    child := 'messages_' || to_char(month, 'YYYY_MM');
    IF to_regclass('assistant.' || child) IS NULL THEN
      EXECUTE format(
        'CREATE TABLE assistant.%I PARTITION OF assistant.messages FOR VALUES FROM (%L) TO (%L)',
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
    JOIN pg_namespace n ON n.oid = p.relnamespace
    WHERE p.relname = 'messages' AND n.nspname = 'assistant'
  LOOP
    IF existing.name ~ '^messages_[0-9]{4}_[0-9]{2}$'
       AND ((to_date(right(existing.name, 7), 'YYYY_MM') + interval '1 month')::date::text
            || ' 00:00+00')::timestamptz < kept_from
    THEN
      EXECUTE format('DROP TABLE assistant.%I', existing.name);
    END IF;
  END LOOP;
END
$$;
"""


def _run_grants() -> None:
    bind = op.get_bind()
    runtime = os.environ.get("POSTGRES_USER")
    if runtime:
        bind.execute(sa.text("SELECT set_config('assistant.app_role', :role, false)"), {"role": runtime})
    bind.exec_driver_sql(GRANTS.read_text())


def upgrade() -> None:
    op.create_table(
        "messages",
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("turn_id", sa.Uuid(), nullable=True),
        sa.Column("role", sa.String(length=10), nullable=False),
        sa.Column("agent", sa.String(length=20), nullable=True),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("body", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint("role IN ('person', 'assistant')", name=op.f("ck_messages_role")),
        sa.PrimaryKeyConstraint("session_id", "seq", "created_at", name=op.f("pk_messages")),
        schema="assistant",
        postgresql_partition_by="RANGE (created_at)",
    )
    op.execute("ALTER TABLE assistant.messages ENABLE ROW LEVEL SECURITY")
    op.create_table(
        "wakeups",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(length=7), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("run_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'done', 'dead')", name=op.f("ck_wakeups_state")
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["assistant.sessions.id"],
            name=op.f("fk_wakeups_session_id_sessions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_wakeups")),
        schema="assistant",
    )
    op.create_index(
        "uq_wakeups_queued",
        "wakeups",
        ["session_id"],
        unique=True,
        schema="assistant",
        postgresql_where=sa.text("state = 'queued'"),
    )
    op.create_index(
        "uq_wakeups_running",
        "wakeups",
        ["session_id"],
        unique=True,
        schema="assistant",
        postgresql_where=sa.text("state = 'running'"),
    )
    op.execute(MAINTAIN)
    _run_grants()
    op.execute("SELECT assistant.messages_maintain()")


def downgrade() -> None:
    op.drop_table("wakeups", schema="assistant")
    op.drop_table("messages", schema="assistant")
    op.execute("DROP FUNCTION assistant.messages_maintain()")
