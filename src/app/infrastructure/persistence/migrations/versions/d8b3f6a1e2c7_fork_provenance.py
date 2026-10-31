"""a playbook remembers the version it was forked from

Revision ID: d8b3f6a1e2c7
Revises: c4a7e2f9d1b6
Create Date: 2026-10-31 23:45:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d8b3f6a1e2c7"
down_revision: str | None = "c4a7e2f9d1b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """`FORK_SPEC.md` K5. Nullable and NULL for every existing row: no backfill."""
    op.add_column("playbooks", sa.Column("forked_from_version_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_playbooks_forked_from_version_id_playbook_versions",
        "playbooks",
        "playbook_versions",
        ["forked_from_version_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_playbooks_forked_from_version_id_playbook_versions", "playbooks", type_="foreignkey"
    )
    op.drop_column("playbooks", "forked_from_version_id")
