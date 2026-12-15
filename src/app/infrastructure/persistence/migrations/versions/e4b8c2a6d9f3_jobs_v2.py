"""Jobs without a version: inspect and reboot (MACHINE_INSIGHT_PLAN 2.2).

Revision ID: e4b8c2a6d9f3
Revises: d8a3b6e9f4c1

Expand only. The previous release crashes mapping an inspect or reboot row, so the rollback order
is in `MACHINE_INSIGHT_PLAN` 2.6: delete those rows, downgrade, then the previous image.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e4b8c2a6d9f3"
down_revision: str | None = "d8a3b6e9f4c1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PRUNE_BLOBS = r"""
CREATE OR REPLACE FUNCTION prune_blobs(p_grace_seconds integer, p_batch integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  grace interval := make_interval(secs => greatest(p_grace_seconds, 3600));
  removed integer;
BEGIN
  DELETE FROM blobs WHERE hash IN (
    SELECT b.hash FROM blobs b
    WHERE b.touched_at < now() - grace
      AND NOT EXISTS (SELECT 1 FROM machines r WHERE r.facts_hash = b.hash)
      AND NOT EXISTS (SELECT 1 FROM compiled_scripts r WHERE r.content_hash = b.hash)
      AND NOT EXISTS (SELECT 1 FROM jobs r WHERE r.log_hash = b.hash)
      AND NOT EXISTS (SELECT 1 FROM jobs r WHERE r.result_hash = b.hash)
      AND NOT EXISTS (SELECT 1 FROM machine_inventories r WHERE r.inventory_hash = b.hash)
      AND NOT EXISTS (SELECT 1 FROM machine_inventories r WHERE r.previous_hash = b.hash)
    LIMIT least(greatest(p_batch, 1), 5000) FOR UPDATE SKIP LOCKED
  ) AND touched_at < now() - grace;
  GET DIAGNOSTICS removed = ROW_COUNT;
  RETURN removed;
END
$$;
"""

PRUNE_BLOBS_BEFORE = PRUNE_BLOBS.replace(
    "      AND NOT EXISTS (SELECT 1 FROM jobs r WHERE r.result_hash = b.hash)\n", ""
)


def upgrade() -> None:
    op.alter_column("jobs", "playbook_id", nullable=True)
    op.alter_column("jobs", "version_id", nullable=True)
    op.add_column(
        "jobs", sa.Column("params", sa.Text(), nullable=False, server_default=sa.text("'{}'"))
    )
    op.add_column("jobs", sa.Column("result_hash", sa.String(length=64), nullable=True))
    op.add_column("jobs", sa.Column("claim_boot_id", sa.String(length=64), nullable=True))
    op.drop_constraint(op.f("ck_jobs_kind"), "jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_jobs_kind"), "jobs", "kind IN ('apply', 'check', 'inspect', 'reboot')"
    )
    op.drop_constraint(op.f("ck_jobs_state"), "jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_jobs_state"),
        "jobs",
        "state IN ('queued', 'running', 'awaiting_reboot', 'finished', 'cancelled', 'expired')",
    )
    op.create_check_constraint(
        op.f("ck_jobs_version_by_kind"),
        "jobs",
        "(kind IN ('apply', 'check')) = (version_id IS NOT NULL AND playbook_id IS NOT NULL)",
    )
    op.drop_index("uq_jobs_running", table_name="jobs")
    op.create_index(
        "uq_jobs_running",
        "jobs",
        ["machine_id"],
        unique=True,
        postgresql_where=sa.text("state IN ('running', 'awaiting_reboot')"),
    )
    op.create_index(
        "uq_jobs_queued_inspect",
        "jobs",
        ["machine_id", sa.text("((params::jsonb)->>'inspection')")],
        unique=True,
        postgresql_where=sa.text("kind = 'inspect' AND state = 'queued'"),
    )
    op.create_index(
        "uq_jobs_queued_reboot",
        "jobs",
        ["machine_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'reboot' AND state = 'queued'"),
    )
    op.create_index(
        "ix_jobs_awaiting",
        "jobs",
        ["lease_until"],
        postgresql_where=sa.text("state = 'awaiting_reboot'"),
    )
    op.create_index("ix_jobs_result_hash", "jobs", ["result_hash"])
    op.execute(PRUNE_BLOBS)


def downgrade() -> None:
    op.execute(PRUNE_BLOBS_BEFORE)
    op.drop_index("ix_jobs_result_hash", table_name="jobs")
    op.drop_index("ix_jobs_awaiting", table_name="jobs")
    op.drop_index("uq_jobs_queued_reboot", table_name="jobs")
    op.drop_index("uq_jobs_queued_inspect", table_name="jobs")
    op.drop_index("uq_jobs_running", table_name="jobs")
    op.create_index(
        "uq_jobs_running",
        "jobs",
        ["machine_id"],
        unique=True,
        postgresql_where=sa.text("state = 'running'"),
    )
    op.drop_constraint(op.f("ck_jobs_version_by_kind"), "jobs", type_="check")
    op.drop_constraint(op.f("ck_jobs_state"), "jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_jobs_state"),
        "jobs",
        "state IN ('queued', 'running', 'finished', 'cancelled', 'expired')",
    )
    op.drop_constraint(op.f("ck_jobs_kind"), "jobs", type_="check")
    op.create_check_constraint(op.f("ck_jobs_kind"), "jobs", "kind IN ('apply', 'check')")
    op.drop_column("jobs", "claim_boot_id")
    op.drop_column("jobs", "result_hash")
    op.drop_column("jobs", "params")
    op.alter_column("jobs", "version_id", nullable=False)
    op.alter_column("jobs", "playbook_id", nullable=False)
