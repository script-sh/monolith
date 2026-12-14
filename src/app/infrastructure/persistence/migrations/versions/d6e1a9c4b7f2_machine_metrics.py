"""Machine metrics: raw samples by day, 5-minute rollups by month (MACHINE_INSIGHT_PLAN 3.2).

Revision ID: d6e1a9c4b7f2
Revises: c4d8e2a7b1f6

Expand only: new tables, a maintenance function and five nullable summary columns on `machines`.
There is no DEFAULT partition on purpose: a missing day only loses samples, and the function
creates seven days ahead.
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d6e1a9c4b7f2"
down_revision: str | None = "c4d8e2a7b1f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAINTAIN = r"""
CREATE FUNCTION machine_metrics_maintain(p_rollup_days integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
  today date := (now() AT TIME ZONE 'UTC')::date;
  day date;
  month date;
  child text;
  existing record;
BEGIN
  FOR step IN -1..7 LOOP
    day := today + step;
    child := 'machine_metrics_' || to_char(day, 'YYYYMMDD');
    IF to_regclass(child) IS NULL THEN
      EXECUTE format(
        'CREATE TABLE %I PARTITION OF machine_metrics FOR VALUES FROM (%L) TO (%L)',
        child, day::text || ' 00:00+00', (day + 1)::text || ' 00:00+00'
      );
    END IF;
  END LOOP;
  FOR step IN 0..1 LOOP
    month := (date_trunc('month', now() AT TIME ZONE 'UTC') + make_interval(months => step))::date;
    child := 'machine_metrics_5m_' || to_char(month, 'YYYY_MM');
    IF to_regclass(child) IS NULL THEN
      EXECUTE format(
        'CREATE TABLE %I PARTITION OF machine_metrics_5m FOR VALUES FROM (%L) TO (%L)',
        child, month::text || ' 00:00+00', (month + interval '1 month')::date::text || ' 00:00+00'
      );
    END IF;
  END LOOP;
  FOR existing IN
    SELECT c.relname AS name FROM pg_inherits i
    JOIN pg_class c ON c.oid = i.inhrelid
    JOIN pg_class p ON p.oid = i.inhparent
    WHERE p.relname = 'machine_metrics'
  LOOP
    IF existing.name ~ '^machine_metrics_[0-9]{8}$'
       AND to_date(right(existing.name, 8), 'YYYYMMDD') < today - 2
    THEN
      EXECUTE format('DROP TABLE %I', existing.name);
    END IF;
  END LOOP;
  FOR existing IN
    SELECT c.relname AS name FROM pg_inherits i
    JOIN pg_class c ON c.oid = i.inhrelid
    JOIN pg_class p ON p.oid = i.inhparent
    WHERE p.relname = 'machine_metrics_5m'
  LOOP
    IF existing.name ~ '^machine_metrics_5m_[0-9]{4}_[0-9]{2}$'
       AND (to_date(right(existing.name, 7), 'YYYY_MM') + interval '1 month')
           < now() - make_interval(days => greatest(p_rollup_days, 1))
    THEN
      EXECUTE format('DROP TABLE %I', existing.name);
    END IF;
  END LOOP;
END
$$;
"""


def upgrade() -> None:
    op.create_table(
        "machine_metrics",
        sa.Column("machine_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("interval_seconds", sa.SmallInteger(), nullable=False),
        sa.Column("cpu_avg", sa.REAL()),
        sa.Column("cpu_max", sa.REAL()),
        sa.Column("load1", sa.REAL()),
        sa.Column("load5", sa.REAL()),
        sa.Column("load15", sa.REAL()),
        sa.Column("mem_used_mb", sa.Integer()),
        sa.Column("mem_used_max_mb", sa.Integer()),
        sa.Column("mem_cached_mb", sa.Integer()),
        sa.Column("mem_total_mb", sa.Integer()),
        sa.Column("swap_used_mb", sa.Integer()),
        sa.Column("disk_read_bps", sa.Double()),
        sa.Column("disk_write_bps", sa.Double()),
        sa.Column("net_rx_bps", sa.Double()),
        sa.Column("net_tx_bps", sa.Double()),
        sa.Column("processes", sa.Integer()),
        sa.Column(
            "disks",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("cpu_per_core", postgresql.ARRAY(sa.REAL())),
        sa.ForeignKeyConstraint(
            ["machine_id"], ["machines.id"], name=op.f("fk_machine_metrics_machine_id_machines"),
            ondelete="CASCADE",
        ),
        postgresql_partition_by="RANGE (at)",
    )
    op.create_index("ix_machine_metrics_machine_at", "machine_metrics", ["machine_id", sa.text("at DESC")])
    op.create_table(
        "machine_metrics_5m",
        sa.Column("machine_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("bucket", sa.DateTime(timezone=True), nullable=False),
        sa.Column("samples", sa.SmallInteger(), nullable=False),
        sa.Column("cpu_avg", sa.REAL()),
        sa.Column("cpu_max", sa.REAL()),
        sa.Column("cpu_p95", sa.REAL()),
        sa.Column("load1_avg", sa.REAL()),
        sa.Column("mem_used_avg_mb", sa.Integer()),
        sa.Column("mem_used_max_mb", sa.Integer()),
        sa.Column("mem_total_mb", sa.Integer()),
        sa.Column("swap_used_max_mb", sa.Integer()),
        sa.Column("disk_read_bps_avg", sa.Double()),
        sa.Column("disk_write_bps_avg", sa.Double()),
        sa.Column("net_rx_bps_avg", sa.Double()),
        sa.Column("net_tx_bps_avg", sa.Double()),
        sa.Column(
            "disks_max",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("machine_id", "bucket", name=op.f("pk_machine_metrics_5m")),
        postgresql_partition_by="RANGE (bucket)",
    )
    op.add_column("machines", sa.Column("metrics_at", sa.DateTime(timezone=True)))
    op.add_column("machines", sa.Column("cpu_now", sa.REAL()))
    op.add_column("machines", sa.Column("mem_used_now_mb", sa.Integer()))
    op.add_column("machines", sa.Column("mem_total_now_mb", sa.Integer()))
    op.add_column("machines", sa.Column("disk_max_used_percent", sa.REAL()))
    op.execute(MAINTAIN)
    op.execute("REVOKE EXECUTE ON FUNCTION machine_metrics_maintain(integer) FROM PUBLIC")
    runtime = os.environ.get("POSTGRES_USER")
    bind = op.get_bind()
    if runtime and bind.execute(
        sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role AND rolname <> current_user"),
        {"role": runtime},
    ).first():
        role = bind.dialect.identifier_preparer.quote(runtime)
        op.execute(f"GRANT EXECUTE ON FUNCTION machine_metrics_maintain(integer) TO {role}")
    op.execute("SELECT machine_metrics_maintain(30)")


def downgrade() -> None:
    for column in (
        "disk_max_used_percent",
        "mem_total_now_mb",
        "mem_used_now_mb",
        "cpu_now",
        "metrics_at",
    ):
        op.drop_column("machines", column)
    op.execute("DROP FUNCTION machine_metrics_maintain(integer)")
    op.drop_table("machine_metrics_5m")
    op.drop_table("machine_metrics")
