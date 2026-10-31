"""what machines report they installed, and what OSV says about it

Revision ID: f7c2a8e5d3b9
Revises: e2a9c7d4b8f1
Create Date: 2026-11-01 01:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "f7c2a8e5d3b9"
down_revision: str | None = "e2a9c7d4b8f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """`VULNERABILITIES_SPEC.md` V1, V3."""
    op.add_column(
        "version_runs",
        sa.Column(
            "packages",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.create_table(
        "osv_advisories",
        sa.Column("id", sa.String(length=100), nullable=False),
        sa.Column("modified", sa.String(length=40), nullable=False),
        sa.Column("document", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "fetched_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_osv_advisories")),
    )
    op.create_table(
        "package_scans",
        sa.Column("ecosystem", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("version", sa.String(length=100), nullable=False),
        sa.Column(
            "fixable",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("unfixed", sa.Integer(), nullable=False),
        sa.Column("scanned_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("ecosystem", "name", "version", name=op.f("pk_package_scans")),
    )


def downgrade() -> None:
    op.drop_table("package_scans")
    op.drop_table("osv_advisories")
    op.drop_column("version_runs", "packages")
