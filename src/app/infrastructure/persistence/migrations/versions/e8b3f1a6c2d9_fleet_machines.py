"""fleet: enrolled machines with labels, heartbeat and facts

Revision ID: e8b3f1a6c2d9
Revises: d2a7c5e9f1b4
Create Date: 2026-11-01 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e8b3f1a6c2d9"
down_revision: str | None = "d2a7c5e9f1b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """`FLEET_SPEC.md` E1. A new table only; servers become machines when their agent enrols."""
    op.create_table(
        "machines",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("labels", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("token_id", sa.BigInteger(), nullable=True),
        sa.Column("credential_hash", sa.String(length=64), nullable=False),
        sa.Column("credential_prefix", sa.String(length=12), nullable=False),
        sa.Column(
            "enrolled_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_address", postgresql.INET(), nullable=True),
        sa.Column("agent_version", sa.String(length=64), nullable=True),
        sa.Column("facts", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("facts_hash", sa.String(length=64), nullable=True),
        sa.Column("facts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "length(credential_hash) = 64", name=op.f("ck_machines_credential_hash_is_sha256")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_machines_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["token_id"],
            ["machine_tokens.id"],
            name=op.f("fk_machines_token_id_machine_tokens"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_machines")),
        sa.UniqueConstraint("credential_hash", name=op.f("uq_machines_credential_hash")),
    )
    op.create_index(
        "ix_machines_workspace_id_revoked_at", "machines", ["workspace_id", "revoked_at"]
    )
    op.create_index("ix_machines_labels", "machines", ["labels"], postgresql_using="gin")


def downgrade() -> None:
    op.drop_index("ix_machines_labels", table_name="machines")
    op.drop_index("ix_machines_workspace_id_revoked_at", table_name="machines")
    op.drop_table("machines")
