"""playbook ip rules

Revision ID: 9b2e4c7d1a30
Revises: 3f1c8ad04b72
Create Date: 2026-10-29 21:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "9b2e4c7d1a30"
down_revision: str | None = "3f1c8ad04b72"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """`DESIGN.md` §3 declared this table without a cascade. The purge job hard-deletes private
    playbooks with a plain DELETE, so the cascade is what keeps a single rule from failing the
    purge for its owner - `IP_RULES_SPEC.md` §1.

    The native `cidr` type rejects host bits set, which is the same refusal the domain makes, so
    a row that bypassed the application still could not widen a typo into a range.
    """
    op.create_table(
        "playbook_ip_rules",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("playbook_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("mode", sa.String(length=5), nullable=False),
        sa.Column("cidr", postgresql.CIDR(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("mode IN ('allow', 'deny')", name=op.f("ck_playbook_ip_rules_mode_known")),
        sa.ForeignKeyConstraint(
            ["playbook_id"],
            ["playbooks.id"],
            name=op.f("fk_playbook_ip_rules_playbook_id_playbooks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_playbook_ip_rules")),
        sa.UniqueConstraint(
            "playbook_id", "mode", "cidr", name=op.f("uq_playbook_ip_rules_playbook_id_mode_cidr")
        ),
    )


def downgrade() -> None:
    """Loses every rule. A private playbook that relied on an allow rule is then refused to
    everyone - the fail-safe direction. A public one stops refusing the addresses it denied."""
    op.drop_table("playbook_ip_rules")
