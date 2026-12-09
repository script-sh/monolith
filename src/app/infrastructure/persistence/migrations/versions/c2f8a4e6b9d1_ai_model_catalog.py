import sqlalchemy as sa
from alembic import op

revision = "c2f8a4e6b9d1"
down_revision = "b7e3d9a1c4f8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ai_providers", sa.Column("catalog_refreshed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("ai_providers", sa.Column("catalog_outcome", sa.String(24), nullable=True))
    op.add_column(
        "ai_providers",
        sa.Column("catalog_complete", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "ai_model_catalog",
        sa.Column(
            "provider_id",
            sa.Uuid(),
            sa.ForeignKey(
                "ai_providers.id",
                ondelete="CASCADE",
                name=op.f("fk_ai_model_catalog_provider_id_ai_providers"),
            ),
            nullable=False,
        ),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("name", sa.String(200), nullable=True),
        sa.Column("context_window", sa.Integer(), nullable=True),
        sa.Column("max_output_tokens", sa.Integer(), nullable=True),
        sa.Column("input_usd_per_mtok", sa.Numeric(10, 4), nullable=True),
        sa.Column("output_usd_per_mtok", sa.Numeric(10, 4), nullable=True),
        sa.Column("price_source", sa.String(8), nullable=True),
        sa.Column("price_table_version", sa.String(16), nullable=True),
        sa.Column("tool_calling", sa.Boolean(), nullable=True),
        sa.Column("effort", sa.Boolean(), nullable=True),
        sa.Column("effort_style", sa.String(10), nullable=True),
        sa.Column("forced_tools", sa.Boolean(), nullable=True),
        sa.Column("image_input", sa.Boolean(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("missing_since", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("provider_id", "model", name=op.f("pk_ai_model_catalog")),
        sa.CheckConstraint(
            "price_source IN ('provider', 'table')", name=op.f("ck_ai_model_catalog_price_source_known")
        ),
        sa.CheckConstraint(
            "effort_style IN ('reasoning', 'effort')", name=op.f("ck_ai_model_catalog_effort_style_known")
        ),
        sa.CheckConstraint(
            "(input_usd_per_mtok IS NULL) = (output_usd_per_mtok IS NULL)",
            name=op.f("ck_ai_model_catalog_prices_paired"),
        ),
    )


def downgrade() -> None:
    op.execute("DELETE FROM tasks WHERE kind = 'ai.refresh_catalog'")
    op.drop_table("ai_model_catalog")
    op.drop_column("ai_providers", "catalog_complete")
    op.drop_column("ai_providers", "catalog_outcome")
    op.drop_column("ai_providers", "catalog_refreshed_at")
