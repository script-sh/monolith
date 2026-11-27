"""Security gaps S5 and S12: fair claims of analysis tasks, labels set by an admin.

Expand only: a column with a default and an index, so the previous image runs unchanged (it
names neither). `machine_tokens.agent_labels` defaults to false - a token that existed before
this keeps enrolling, but the labels its machines send are dropped from now on; an admin turns
it on per token where the old behaviour is wanted. Rolled back by the downgrade.

Revision ID: b3d8f1a6c2e4
Revises: a9c4e2f7b1d3
"""

import sqlalchemy as sa
from alembic import op

revision: str = "b3d8f1a6c2e4"
down_revision: str | None = "a9c4e2f7b1d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "machine_tokens",
        sa.Column("agent_labels", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_index(
        "ix_tasks_queued_by_workspace",
        "tasks",
        ["kind", "workspace_id", "run_at"],
        unique=False,
        postgresql_where=sa.text("state = 'queued'"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_tasks_queued_by_workspace",
        table_name="tasks",
        postgresql_where=sa.text("state = 'queued'"),
    )
    op.drop_column("machine_tokens", "agent_labels")
