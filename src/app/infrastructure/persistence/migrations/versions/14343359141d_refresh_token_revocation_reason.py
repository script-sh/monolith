"""refresh token revocation reason

Revision ID: 14343359141d
Revises: bfd7a5b79b7c
Create Date: 2026-09-05 16:15:41.250754

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = "14343359141d"
down_revision: str | None = "bfd7a5b79b7c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "refresh_tokens", sa.Column("revoked_reason", sa.String(length=10), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("refresh_tokens", "revoked_reason")
