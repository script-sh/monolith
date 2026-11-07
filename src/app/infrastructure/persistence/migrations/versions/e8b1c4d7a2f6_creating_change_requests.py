"""Change requests that create a playbook (PROPOSE_PLAYBOOK_SPEC N1).

Expand only. A downgrade deletes the creating requests first: restoring NOT NULL cannot keep a
request that never had a playbook.

Revision ID: e8b1c4d7a2f6
Revises: d4a8f2c6e1b7
"""

import sqlalchemy as sa
from alembic import op

revision: str = "e8b1c4d7a2f6"
down_revision: str | None = "d4a8f2c6e1b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "change_requests",
        sa.Column("kind", sa.String(length=8), nullable=False, server_default="change"),
    )
    op.add_column("change_requests", sa.Column("title", sa.String(length=200), nullable=True))
    op.alter_column("change_requests", "playbook_id", nullable=True)
    op.alter_column("change_requests", "base_version_id", nullable=True)
    op.create_check_constraint(
        op.f("ck_change_requests_kind_target"),
        "change_requests",
        "(kind = 'change' AND playbook_id IS NOT NULL AND base_version_id IS NOT NULL) "
        "OR (kind = 'create' AND base_version_id IS NULL AND title IS NOT NULL)",
    )


def downgrade() -> None:
    op.execute("DELETE FROM change_requests WHERE kind = 'create'")
    op.drop_constraint(op.f("ck_change_requests_kind_target"), "change_requests", type_="check")
    op.alter_column("change_requests", "base_version_id", nullable=False)
    op.alter_column("change_requests", "playbook_id", nullable=False)
    op.drop_column("change_requests", "title")
    op.drop_column("change_requests", "kind")
