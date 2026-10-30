"""version analyses

Revision ID: c4e7a2b9d1f6
Revises: b8d1e5f3a7c4
Create Date: 2026-10-31 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "c4e7a2b9d1f6"
down_revision: str | None = "b8d1e5f3a7c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """`ANALYSIS_SPEC.md`: the table `DESIGN.md` §3 sketched, keyed by version (one analysis each),
    with the content key that lets identical content share one judgement."""
    op.create_table(
        "version_analyses",
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("content_key", sa.String(length=64), nullable=False),
        sa.Column("attempts", sa.SmallInteger(), nullable=False),
        sa.Column("analyzer", sa.String(length=80), nullable=True),
        sa.Column("verdict", sa.String(length=16), nullable=True),
        sa.Column("risk_score", sa.Integer(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("findings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'completed', 'failed', 'skipped')",
            name=op.f("ck_version_analyses_status_known"),
        ),
        sa.CheckConstraint(
            "verdict IS NULL OR verdict IN ('info', 'low', 'medium', 'high', 'critical')",
            name=op.f("ck_version_analyses_verdict_known"),
        ),
        sa.CheckConstraint(
            "risk_score IS NULL OR (risk_score >= 0 AND risk_score <= 100)",
            name=op.f("ck_version_analyses_risk_score_range"),
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["playbook_versions.id"],
            name=op.f("fk_version_analyses_version_id_playbook_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("version_id", name=op.f("pk_version_analyses")),
    )
    op.create_index(
        "ix_version_analyses_content_key", "version_analyses", ["content_key"], unique=False
    )


def downgrade() -> None:
    """Every analysis is lost; versions are unaffected, and the sweep re-analyses recent ones."""
    op.drop_index("ix_version_analyses_content_key", table_name="version_analyses")
    op.drop_table("version_analyses")
