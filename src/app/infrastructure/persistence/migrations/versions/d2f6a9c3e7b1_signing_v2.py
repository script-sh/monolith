"""Signing v2: stored script signatures and signed jobs (SIGNING_V2_PLAN V1, V3).

Expand only: a new insert-only table and a nullable column, so the previous image runs unchanged.
Rolled back by the downgrade (nothing else reads either).

Revision ID: d2f6a9c3e7b1
Revises: e1a5c9d3f7b2
"""

import os

import sqlalchemy as sa
from alembic import op

revision: str = "d2f6a9c3e7b1"
down_revision: str | None = "e1a5c9d3f7b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "version_signatures",
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("key_id", sa.String(length=16), nullable=False),
        sa.Column("signature", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["playbook_versions.id"],
            name=op.f("fk_version_signatures_version_id_playbook_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("version_id", name=op.f("pk_version_signatures")),
    )
    op.add_column("jobs", sa.Column("signature", sa.Text(), nullable=True))
    runtime = os.environ.get("POSTGRES_USER")
    bind = op.get_bind()
    if runtime and bind.execute(
        sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role AND rolname <> current_user"),
        {"role": runtime},
    ).first():
        role = bind.dialect.identifier_preparer.quote(runtime)
        op.execute(f"REVOKE UPDATE, DELETE, TRUNCATE ON version_signatures FROM {role}")


def downgrade() -> None:
    op.drop_column("jobs", "signature")
    op.drop_table("version_signatures")
