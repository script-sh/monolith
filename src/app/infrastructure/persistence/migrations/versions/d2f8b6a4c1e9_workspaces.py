"""workspaces

Revision ID: d2f8b6a4c1e9
Revises: c4e7a2b9d1f6
Create Date: 2026-10-30 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d2f8b6a4c1e9"
down_revision: str | None = "c4e7a2b9d1f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """`WORKSPACES_SPEC.md` K1-K4: workspaces, members and invitations, then a personal
    workspace for every user that exists - active, deactivated and the ghost - with their
    playbooks moved into it, so the column can be NOT NULL from the first second."""
    op.create_table(
        "workspaces",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("personal_owner_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('personal', 'organization')", name=op.f("ck_workspaces_kind")
        ),
        sa.CheckConstraint(
            "(kind = 'personal') = (personal_owner_id IS NOT NULL)",
            name=op.f("ck_workspaces_personal_owner"),
        ),
        sa.ForeignKeyConstraint(
            ["personal_owner_id"],
            ["users.id"],
            name=op.f("fk_workspaces_personal_owner_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workspaces")),
        sa.UniqueConstraint("personal_owner_id", name=op.f("uq_workspaces_personal_owner_id")),
    )
    op.create_table(
        "workspace_members",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("role", sa.String(length=10), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "role IN ('owner', 'admin', 'editor', 'viewer')",
            name=op.f("ck_workspace_members_role"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_workspace_members_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_workspace_members_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("workspace_id", "user_id", name=op.f("pk_workspace_members")),
    )
    op.create_index(
        "ix_workspace_members_user_id", "workspace_members", ["user_id"], unique=False
    )
    op.create_table(
        "workspace_invitations",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=70), nullable=False),
        sa.Column("role", sa.String(length=10), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("invited_by", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "role IN ('admin', 'editor', 'viewer')", name=op.f("ck_workspace_invitations_role")
        ),
        sa.ForeignKeyConstraint(
            ["invited_by"],
            ["users.id"],
            name=op.f("fk_workspace_invitations_invited_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_workspace_invitations_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workspace_invitations")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_workspace_invitations_token_hash")),
    )
    op.create_index(
        "uq_workspace_invitations_pending",
        "workspace_invitations",
        ["workspace_id", "email"],
        unique=True,
        postgresql_where=sa.text("accepted_at IS NULL AND revoked_at IS NULL"),
    )

    op.execute(
        """
        INSERT INTO workspaces (id, kind, name, personal_owner_id, created_at)
        SELECT gen_random_uuid(), 'personal', 'Personal', u.id, u.created_at FROM users u
        """
    )
    op.execute(
        """
        INSERT INTO workspace_members (workspace_id, user_id, role, created_at)
        SELECT w.id, w.personal_owner_id, 'owner', w.created_at
        FROM workspaces w WHERE w.kind = 'personal'
        """
    )

    op.add_column("playbooks", sa.Column("workspace_id", sa.Uuid(), nullable=True))
    op.execute(
        """
        UPDATE playbooks p SET workspace_id = w.id
        FROM workspaces w WHERE w.personal_owner_id = p.user_id
        """
    )
    op.alter_column("playbooks", "workspace_id", nullable=False)
    op.create_foreign_key(
        op.f("fk_playbooks_workspace_id_workspaces"),
        "playbooks",
        "workspaces",
        ["workspace_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_playbooks_workspace_id_updated_at",
        "playbooks",
        ["workspace_id", sa.text("updated_at DESC")],
        unique=False,
    )


def downgrade() -> None:
    """Organisations and membership are lost. Every playbook keeps its author, which is what
    ownership meant before this revision, so an organisation's playbooks fall to whoever wrote
    them."""
    op.drop_index("ix_playbooks_workspace_id_updated_at", table_name="playbooks")
    op.drop_constraint(op.f("fk_playbooks_workspace_id_workspaces"), "playbooks", type_="foreignkey")
    op.drop_column("playbooks", "workspace_id")
    op.drop_index("uq_workspace_invitations_pending", table_name="workspace_invitations")
    op.drop_table("workspace_invitations")
    op.drop_index("ix_workspace_members_user_id", table_name="workspace_members")
    op.drop_table("workspace_members")
    op.drop_table("workspaces")
