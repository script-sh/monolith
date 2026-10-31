"""universal playbooks: a set of targets per version

Revision ID: c4f1e8a2d7b3
Revises: b6e2d9a4c1f7
Create Date: 2026-11-01 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c4f1e8a2d7b3"
down_revision: str | None = "b6e2d9a4c1f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECK = "cardinality(targets) >= 1 AND targets <@ ARRAY['ubuntu', 'debian', 'alpine']::varchar[]"


def upgrade() -> None:
    """`UNIVERSAL_SPEC.md` U17: every existing row becomes the one-element set it always was."""
    for table in ("playbooks", "playbook_versions"):
        op.add_column(table, sa.Column("targets", postgresql.ARRAY(sa.String(30)), nullable=True))
        op.execute(f"UPDATE {table} SET targets = ARRAY[os_target]::varchar[]")
        op.execute("SET CONSTRAINTS ALL IMMEDIATE")
        op.alter_column(table, "targets", nullable=False)
        op.alter_column(table, "os_target", nullable=True)
        op.create_check_constraint(op.f(f"ck_{table}_targets"), table, _CHECK)


def downgrade() -> None:
    for table in ("playbooks", "playbook_versions"):
        op.execute(f"UPDATE {table} SET os_target = targets[1] WHERE os_target IS NULL")
        op.execute("SET CONSTRAINTS ALL IMMEDIATE")
        op.alter_column(table, "os_target", nullable=False)
        op.drop_constraint(op.f(f"ck_{table}_targets"), table, type_="check")
        op.drop_column(table, "targets")
