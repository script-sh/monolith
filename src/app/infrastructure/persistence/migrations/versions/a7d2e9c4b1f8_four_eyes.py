"""four-eyes approval of versions

Revision ID: a7d2e9c4b1f8
Revises: f3c8d1a6b4e2
Create Date: 2026-10-31 21:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7d2e9c4b1f8"
down_revision: str | None = "f3c8d1a6b4e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """`FOUR_EYES_SPEC.md` F1, F3. Off everywhere, and no existing version gets a row: every
    version minted before this is approved by construction."""
    op.add_column(
        "workspace_policies",
        sa.Column("four_eyes", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_table(
        "version_approvals",
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(length=10), nullable=False),
        sa.Column("requested_by", sa.BigInteger(), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by", sa.BigInteger(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.CheckConstraint(
            "state IN ('pending', 'approved', 'rejected')",
            name=op.f("ck_version_approvals_state_known"),
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["playbook_versions.id"],
            name=op.f("fk_version_approvals_version_id_playbook_versions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name=op.f("fk_version_approvals_requested_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"],
            ["users.id"],
            name=op.f("fk_version_approvals_decided_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("version_id", name=op.f("pk_version_approvals")),
    )
    op.create_index("ix_version_approvals_state", "version_approvals", ["state"], unique=False)


def downgrade() -> None:
    """Approvals are lost and every version serves again; rejected ones included."""
    op.drop_index("ix_version_approvals_state", table_name="version_approvals")
    op.drop_table("version_approvals")
    op.drop_column("workspace_policies", "four_eyes")
