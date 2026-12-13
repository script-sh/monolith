import sqlalchemy as sa
from alembic import op

revision = "d5a1f7c3e9b2"
down_revision = "c2f8a4e6b9d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_chat_models",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey(
                "workspaces.id",
                ondelete="CASCADE",
                name=op.f("fk_ai_chat_models_workspace_id_workspaces"),
            ),
            nullable=False,
        ),
        sa.Column("provider_id", sa.Uuid(), nullable=True),
        sa.Column("model", sa.String(200), nullable=True),
        sa.Column("label", sa.String(80), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("max_output_tokens", sa.Integer(), nullable=False, server_default="4096"),
        sa.Column("input_usd_per_mtok", sa.Numeric(10, 4), nullable=True),
        sa.Column("output_usd_per_mtok", sa.Numeric(10, 4), nullable=True),
        sa.Column(
            "tool_calling_confirmed", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("effort_confirmed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("context_window", sa.Integer(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_by",
            sa.BigInteger(),
            sa.ForeignKey(
                "users.id", ondelete="SET NULL", name=op.f("fk_ai_chat_models_created_by_users")
            ),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_chat_models")),
        sa.ForeignKeyConstraint(
            ["provider_id", "workspace_id"],
            ["ai_providers.id", "ai_providers.workspace_id"],
            name=op.f("fk_ai_chat_models_provider_id_ai_providers"),
        ),
        sa.CheckConstraint(
            "(provider_id IS NULL) = (model IS NULL)",
            name=op.f("ck_ai_chat_models_platform_has_no_model"),
        ),
        sa.CheckConstraint(
            "(input_usd_per_mtok IS NULL) = (output_usd_per_mtok IS NULL)",
            name=op.f("ck_ai_chat_models_prices_paired"),
        ),
        sa.CheckConstraint(
            "input_usd_per_mtok IS NULL OR "
            "(input_usd_per_mtok >= 0 AND output_usd_per_mtok >= 0)",
            name=op.f("ck_ai_chat_models_prices_nonnegative"),
        ),
        sa.CheckConstraint(
            "max_output_tokens BETWEEN 256 AND 32000",
            name=op.f("ck_ai_chat_models_max_output_tokens_range"),
        ),
        sa.CheckConstraint(
            "provider_id IS NOT NULL OR (input_usd_per_mtok IS NULL "
            "AND NOT tool_calling_confirmed AND NOT effort_confirmed)",
            name=op.f("ck_ai_chat_models_platform_plain"),
        ),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_ai_chat_models_entry "
        "ON ai_chat_models (workspace_id, provider_id, model) NULLS NOT DISTINCT"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_ai_chat_models_default ON ai_chat_models (workspace_id) "
        "WHERE is_default"
    )
    op.create_index("ix_ai_chat_models_provider", "ai_chat_models", ["provider_id", "model"])
    op.add_column("ai_usage", sa.Column("input_usd_per_mtok", sa.Numeric(10, 4), nullable=True))
    op.add_column("ai_usage", sa.Column("output_usd_per_mtok", sa.Numeric(10, 4), nullable=True))
    op.execute(
        "INSERT INTO ai_chat_models (id, workspace_id, provider_id, model, is_default, "
        "max_output_tokens, created_at) "
        "SELECT gen_random_uuid(), w.id, NULL, NULL, "
        "NOT EXISTS (SELECT 1 FROM ai_assignments a "
        "WHERE a.workspace_id = w.id AND a.purpose = 'agent'), 4096, now() "
        "FROM workspaces w"
    )
    op.execute(
        "INSERT INTO ai_chat_models (id, workspace_id, provider_id, model, label, is_default, "
        "max_output_tokens, input_usd_per_mtok, output_usd_per_mtok, tool_calling_confirmed, "
        "effort_confirmed, context_window, verified_at, created_by, created_at) "
        "SELECT gen_random_uuid(), a.workspace_id, a.provider_id, a.model, NULL, true, "
        "a.max_output_tokens, a.input_usd_per_mtok, a.output_usd_per_mtok, true, false, "
        "NULL, a.updated_at, a.updated_by, now() "
        "FROM ai_assignments a WHERE a.purpose = 'agent'"
    )


def downgrade() -> None:
    op.drop_column("ai_usage", "output_usd_per_mtok")
    op.drop_column("ai_usage", "input_usd_per_mtok")
    op.drop_table("ai_chat_models")
