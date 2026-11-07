"""Pulls by machine across playbooks (CAPABILITIES_WAVE2_SPEC W7).

Revision ID: d4a8f2c6e1b7
Revises: c7e3a9d5f2b1
"""

from alembic import op

revision: str = "d4a8f2c6e1b7"
down_revision: str | None = "c7e3a9d5f2b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_pull_events_identity_key_pulled_at", "pull_events", ["identity_key", "pulled_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_pull_events_identity_key_pulled_at", table_name="pull_events")
