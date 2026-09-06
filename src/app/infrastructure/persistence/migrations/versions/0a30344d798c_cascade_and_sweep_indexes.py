"""cascade and sweep indexes

Revision ID: 0a30344d798c
Revises: 14c7f864ec69
Create Date: 2026-08-20 21:26:46.808272

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = "0a30344d798c"
down_revision: str | None = "14c7f864ec69"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """CASCADE is what makes the purge job possible: the previous NO ACTION made deleting a
    user who had ever logged in fail on a foreign-key violation."""
    op.create_index("ix_refresh_tokens_expires_at", "refresh_tokens", ["expires_at"], unique=False)
    op.drop_constraint(
        op.f("fk_refresh_tokens_user_id_users"), "refresh_tokens", type_="foreignkey"
    )
    op.create_foreign_key(
        op.f("fk_refresh_tokens_user_id_users"),
        "refresh_tokens",
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_users_deleted_at",
        "users",
        ["deleted_at"],
        unique=False,
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_users_deleted_at",
        table_name="users",
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )
    op.drop_constraint(
        op.f("fk_refresh_tokens_user_id_users"), "refresh_tokens", type_="foreignkey"
    )
    op.create_foreign_key(
        op.f("fk_refresh_tokens_user_id_users"), "refresh_tokens", "users", ["user_id"], ["id"]
    )
    op.drop_index("ix_refresh_tokens_expires_at", table_name="refresh_tokens")
