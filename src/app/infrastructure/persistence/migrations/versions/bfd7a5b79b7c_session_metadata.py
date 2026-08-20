"""session metadata

Revision ID: bfd7a5b79b7c
Revises: 0a30344d798c
Create Date: 2026-08-20 23:24:03.914281

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "bfd7a5b79b7c"
down_revision: str | None = "0a30344d798c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("refresh_tokens", sa.Column("user_agent", sa.String(length=400), nullable=True))
    op.add_column("refresh_tokens", sa.Column("created_ip", postgresql.INET(), nullable=True))
    op.add_column(
        "refresh_tokens", sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("refresh_tokens", "last_used_at")
    op.drop_column("refresh_tokens", "created_ip")
    op.drop_column("refresh_tokens", "user_agent")
