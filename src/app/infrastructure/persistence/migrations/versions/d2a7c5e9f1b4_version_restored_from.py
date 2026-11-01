"""rollback: the version a version restores

Revision ID: d2a7c5e9f1b4
Revises: c4f1e8a2d7b3
Create Date: 2026-11-01 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d2a7c5e9f1b4"
down_revision: str | None = "c4f1e8a2d7b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """`ROLLBACK_SPEC.md` B5: history only, nullable, and nothing to backfill."""
    op.add_column(
        "playbook_versions", sa.Column("restored_from_version_id", sa.Uuid(), nullable=True)
    )
    op.create_foreign_key(
        op.f("fk_playbook_versions_restored_from_version_id_playbook_versions"),
        "playbook_versions",
        "playbook_versions",
        ["restored_from_version_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_playbook_versions_restored_from_version_id_playbook_versions"),
        "playbook_versions",
        type_="foreignkey",
    )
    op.drop_column("playbook_versions", "restored_from_version_id")
