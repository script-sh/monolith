"""A workspace's own model providers (AI_PROVIDERS_SPEC 4a).

Revision ID: f1a7c3e9b2d4
Revises: e8b1c4d7a2f6
"""

import sqlalchemy as sa
from alembic import op

revision: str = "f1a7c3e9b2d4"
down_revision: str | None = "e8b1c4d7a2f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_providers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("funding", sa.String(length=10), server_default=sa.text("'byok'"), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("base_url", sa.String(length=500), nullable=True),
        sa.Column("key_sealed", sa.LargeBinary(), nullable=False),
        sa.Column("key_hint", sa.String(length=4), nullable=False),
        sa.Column("status", sa.String(length=10), server_default=sa.text("'ok'"), nullable=False),
        sa.Column("last_error", sa.String(length=40), nullable=True),
        sa.Column("last_error_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('openrouter', 'openai', 'anthropic', 'openai_compatible')",
            name=op.f("ck_ai_providers_kind_known"),
        ),
        sa.CheckConstraint("funding = 'byok'", name=op.f("ck_ai_providers_funding_known")),
        sa.CheckConstraint(
            "status IN ('ok', 'unfunded', 'invalid', 'down')",
            name=op.f("ck_ai_providers_status_known"),
        ),
        sa.CheckConstraint(
            "(kind = 'openai_compatible') = (base_url IS NOT NULL)",
            name=op.f("ck_ai_providers_base_url_for_compatible"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_ai_providers_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], name=op.f("fk_ai_providers_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_providers")),
        sa.UniqueConstraint("id", "workspace_id", name="uq_ai_providers_id_workspace"),
        sa.UniqueConstraint("workspace_id", "name", name="uq_ai_providers_workspace_name"),
    )
    op.create_index("ix_ai_providers_workspace_id", "ai_providers", ["workspace_id"])


def downgrade() -> None:
    op.drop_index("ix_ai_providers_workspace_id", table_name="ai_providers")
    op.drop_table("ai_providers")
