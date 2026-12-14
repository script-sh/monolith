"""Machine inventories, their flattened search rows and the scan request flag (MACHINE_INSIGHT_PLAN 4.2).

Revision ID: a4d8e2f6b1c7
Revises: e2b7c4d9a1f3

Expand only: new tables, one nullable column, and prune_blobs() learns the new reference.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a4d8e2f6b1c7"
down_revision: str | None = "e2b7c4d9a1f3"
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
      AND NOT EXISTS (SELECT 1 FROM machine_inventories r WHERE r.inventory_hash = b.hash)
      AND NOT EXISTS (SELECT 1 FROM machine_inventories r WHERE r.previous_hash = b.hash)
    LIMIT least(greatest(p_batch, 1), 5000) FOR UPDATE SKIP LOCKED
  ) AND touched_at < now() - grace;
  GET DIAGNOSTICS removed = ROW_COUNT;
  RETURN removed;
END
$$;
"""

PRUNE_BLOBS_BEFORE = r"""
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
    LIMIT least(greatest(p_batch, 1), 5000) FOR UPDATE SKIP LOCKED
  ) AND touched_at < now() - grace;
  GET DIAGNOSTICS removed = ROW_COUNT;
  RETURN removed;
END
$$;
"""


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.add_column(
        "machines", sa.Column("inventory_requested_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_table(
        "machine_inventories",
        sa.Column("machine_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("inventory_hash", sa.String(length=64), nullable=False),
        sa.Column("previous_hash", sa.String(length=64), nullable=True),
        sa.Column("scanned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("counts", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("errors", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["machine_id"],
            ["machines.id"],
            name=op.f("fk_machine_inventories_machine_id_machines"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["inventory_hash"],
            ["blobs.hash"],
            name=op.f("fk_machine_inventories_inventory_hash_blobs"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["previous_hash"],
            ["blobs.hash"],
            name=op.f("fk_machine_inventories_previous_hash_blobs"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("machine_id", name=op.f("pk_machine_inventories")),
    )
    op.create_index(
        op.f("ix_machine_inventories_inventory_hash"), "machine_inventories", ["inventory_hash"]
    )
    op.create_index(
        op.f("ix_machine_inventories_previous_hash"), "machine_inventories", ["previous_hash"]
    )
    op.create_table(
        "machine_inventory_items",
        sa.Column("machine_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("version", sa.String(length=200), server_default="", nullable=False),
        sa.Column("location", sa.String(length=300), server_default="", nullable=False),
        sa.Column(
            "detail",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["machine_id"],
            ["machines.id"],
            name=op.f("fk_machine_inventory_items_machine_id_machines"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "machine_id", "kind", "name", "version", "location", name=op.f("pk_machine_inventory_items")
        ),
    )
    op.create_index(
        "ix_machine_inventory_items_workspace_kind_name",
        "machine_inventory_items",
        ["workspace_id", "kind", "name"],
    )
    op.execute(
        "CREATE INDEX ix_machine_inventory_items_name_trgm ON machine_inventory_items "
        "USING gin (name gin_trgm_ops)"
    )
    op.execute(PRUNE_BLOBS)


def downgrade() -> None:
    op.execute(PRUNE_BLOBS_BEFORE)
    op.drop_table("machine_inventory_items")
    op.drop_table("machine_inventories")
    op.drop_column("machines", "inventory_requested_at")
