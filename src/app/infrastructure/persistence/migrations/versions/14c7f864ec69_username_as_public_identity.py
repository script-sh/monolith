"""username as public identity

Revision ID: 14c7f864ec69
Revises: a5e84ff65f7f
Create Date: 2026-08-20 19:51:14.242568

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = "14c7f864ec69"
down_revision: str | None = "a5e84ff65f7f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "retired_usernames",
        sa.Column("username", sa.String(length=50), nullable=False),
        sa.Column("confusable_skeleton", sa.String(length=50), nullable=False),
        sa.Column(
            "retired_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("username", name=op.f("pk_retired_usernames")),
    )
    op.create_index(
        op.f("ix_retired_usernames_confusable_skeleton"),
        "retired_usernames",
        ["confusable_skeleton"],
        unique=False,
    )
    op.add_column(
        "users", sa.Column("username_claimed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("users", sa.Column("confusable_skeleton", sa.String(length=50), nullable=True))
    op.create_unique_constraint(
        op.f("uq_users_confusable_skeleton"), "users", ["confusable_skeleton"]
    )


def downgrade() -> None:
    op.drop_constraint(op.f("uq_users_confusable_skeleton"), "users", type_="unique")
    op.drop_column("users", "confusable_skeleton")
    op.drop_column("users", "username_claimed_at")
    op.drop_index(op.f("ix_retired_usernames_confusable_skeleton"), table_name="retired_usernames")
    op.drop_table("retired_usernames")
