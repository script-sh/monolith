"""A workspace's model per purpose, and room for its identity (AI_PROVIDERS_SPEC 4b).

Revision ID: a4d9e2c6b8f1
Revises: f1a7c3e9b2d4
"""

import sqlalchemy as sa
from alembic import op

revision: str = "a4d9e2c6b8f1"
down_revision: str | None = "f1a7c3e9b2d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_assignments",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(length=10), nullable=False),
        sa.Column("provider_id", sa.Uuid(), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column(
            "max_output_tokens", sa.Integer(), server_default=sa.text("4096"), nullable=False
        ),
        sa.Column("input_usd_per_mtok", sa.Numeric(precision=10, scale=4), nullable=True),
        sa.Column("output_usd_per_mtok", sa.Numeric(precision=10, scale=4), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "purpose IN ('generate', 'explain', 'analyze', 'agent')",
            name=op.f("ck_ai_assignments_purpose_known"),
        ),
        sa.CheckConstraint("length(model) > 0", name=op.f("ck_ai_assignments_model_present")),
        sa.CheckConstraint(
            "max_output_tokens BETWEEN 256 AND 32000",
            name=op.f("ck_ai_assignments_max_output_tokens_range"),
        ),
        sa.CheckConstraint(
            "(input_usd_per_mtok IS NULL) = (output_usd_per_mtok IS NULL) "
            "AND input_usd_per_mtok >= 0 AND output_usd_per_mtok >= 0",
            name=op.f("ck_ai_assignments_prices_paired"),
        ),
        sa.ForeignKeyConstraint(
            ["provider_id", "workspace_id"],
            ["ai_providers.id", "ai_providers.workspace_id"],
            name="fk_ai_assignments_provider_id_ai_providers",
            ondelete="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["users.id"], name=op.f("fk_ai_assignments_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"],
            name=op.f("fk_ai_assignments_workspace_id_workspaces"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("workspace_id", "purpose", name=op.f("pk_ai_assignments")),
    )
    op.create_index("ix_ai_assignments_provider_id", "ai_assignments", ["provider_id"])
    op.alter_column(
        "version_analyses",
        "analyzer",
        existing_type=sa.String(length=80),
        type_=sa.String(length=200),
        existing_nullable=True,
    )


def downgrade() -> None:
    op.execute("UPDATE version_analyses SET analyzer = left(analyzer, 80) WHERE length(analyzer) > 80")
    op.alter_column(
        "version_analyses",
        "analyzer",
        existing_type=sa.String(length=200),
        type_=sa.String(length=80),
        existing_nullable=True,
    )
    op.drop_index("ix_ai_assignments_provider_id", table_name="ai_assignments")
    op.drop_table("ai_assignments")
