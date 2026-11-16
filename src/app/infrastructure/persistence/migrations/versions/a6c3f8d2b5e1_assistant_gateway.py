"""Model gateway metering: the chat and the agent on every ai_usage row (ASSISTANT1_SPEC 5c).

Revision ID: a6c3f8d2b5e1
Revises: d4e8a2c6b1f9
"""

import sqlalchemy as sa
from alembic import op

revision: str = "a6c3f8d2b5e1"
down_revision: str | None = "d4e8a2c6b1f9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_usage", sa.Column("session_id", sa.Uuid(), nullable=True))
    op.add_column("ai_usage", sa.Column("agent", sa.String(length=20), nullable=True))


def downgrade() -> None:
    op.drop_column("ai_usage", "agent")
    op.drop_column("ai_usage", "session_id")
