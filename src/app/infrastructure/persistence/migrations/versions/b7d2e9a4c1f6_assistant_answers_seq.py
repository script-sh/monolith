"""Assistant parts name the newest person message their turn had read (assistant parts fix, P1).

Revision ID: b7d2e9a4c1f6
Revises: a6c3f8d2b5e1
"""

import sqlalchemy as sa
from alembic import op

revision: str = "b7d2e9a4c1f6"
down_revision: str | None = "a6c3f8d2b5e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("answers_seq", sa.BigInteger(), nullable=True), schema="assistant")


def downgrade() -> None:
    op.drop_column("messages", "answers_seq", schema="assistant")
