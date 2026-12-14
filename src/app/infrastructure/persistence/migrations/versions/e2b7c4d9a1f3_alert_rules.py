"""Alert rules and their per-machine states (MACHINE_INSIGHT_PLAN 3.3).

Revision ID: e2b7c4d9a1f3
Revises: d6e1a9c4b7f2

Expand only: new tables. Every existing workspace gets the three default rules.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e2b7c4d9a1f3"
down_revision: str | None = "d6e1a9c4b7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULTS = """
INSERT INTO alert_rules (id, workspace_id, name, metric, operator, threshold, for_minutes, severity)
SELECT gen_random_uuid(), w.id, d.name, d.metric, d.operator, d.threshold, d.for_minutes, d.severity
FROM workspaces w
CROSS JOIN (VALUES
  ('Disk almost full', 'disk_percent', '>', 90, 5, 'warning'),
  ('Machine silent', 'silent', '>', 0, 0, 'critical'),
  ('Memory almost exhausted', 'memory_percent', '>', 95, 10, 'warning')
) AS d(name, metric, operator, threshold, for_minutes, severity)
WHERE w.deleted_at IS NULL
"""


def upgrade() -> None:
    op.create_table(
        "alert_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("metric", sa.String(length=32), nullable=False),
        sa.Column("operator", sa.String(length=2), nullable=False),
        sa.Column("threshold", sa.REAL(), nullable=False),
        sa.Column("for_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("mount", sa.String(length=200), nullable=True),
        sa.Column(
            "selector",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("severity", sa.String(length=10), server_default="warning", nullable=False),
        sa.Column("muted_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint("operator IN ('>', '<')", name=op.f("ck_alert_rules_operator")),
        sa.CheckConstraint(
            "severity IN ('info', 'warning', 'critical')", name=op.f("ck_alert_rules_severity")
        ),
        sa.CheckConstraint(
            "for_minutes BETWEEN 0 AND 1440", name=op.f("ck_alert_rules_for_minutes_range")
        ),
        sa.CheckConstraint(
            "metric = 'silent' OR for_minutes >= 1", name=op.f("ck_alert_rules_for_minutes_needed")
        ),
        sa.CheckConstraint(
            "metric IN ('cpu', 'memory_percent', 'swap_mb', 'disk_percent', 'inodes_percent', "
            "'load_per_cpu', 'silent')",
            name=op.f("ck_alert_rules_metric_known"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_alert_rules_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alert_rules")),
    )
    op.create_index("ix_alert_rules_workspace_id", "alert_rules", ["workspace_id"])
    op.create_table(
        "alert_states",
        sa.Column("rule_id", sa.Uuid(), nullable=False),
        sa.Column("machine_id", sa.Uuid(), nullable=False),
        sa.Column("pending_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("firing_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_value", sa.REAL(), nullable=True),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["alert_rules.id"],
            name=op.f("fk_alert_states_rule_id_alert_rules"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["machine_id"],
            ["machines.id"],
            name=op.f("fk_alert_states_machine_id_machines"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("rule_id", "machine_id", name=op.f("pk_alert_states")),
    )
    op.create_index("ix_alert_states_machine_id", "alert_states", ["machine_id"])
    op.execute(DEFAULTS)


def downgrade() -> None:
    op.drop_table("alert_states")
    op.drop_table("alert_rules")
