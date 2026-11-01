"""blob store: the table and the facts summary columns (BLOB_STORE_SPEC R1)

Revision ID: 1e6670ac5b57
Revises: b4e9d2c7a1f3
Create Date: 2026-11-01 23:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "1e6670ac5b57"
down_revision: str | None = "b4e9d2c7a1f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SUMMARY = (
    ("facts_volatile", postgresql.JSONB(astext_type=sa.Text())),
    ("facts_hostname", sa.String(length=200)),
    ("facts_os_id", sa.String(length=64)),
    ("facts_os_version_id", sa.String(length=64)),
    ("facts_arch", sa.String(length=32)),
)


def upgrade() -> None:
    op.create_table(
        "blobs",
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "touched_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("size = octet_length(data)", name=op.f("ck_blobs_size_matches_data")),
        sa.PrimaryKeyConstraint("hash", name=op.f("pk_blobs")),
    )
    op.execute("ALTER TABLE blobs ALTER COLUMN data SET COMPRESSION lz4")
    op.create_index("ix_blobs_touched_at", "blobs", ["touched_at"])

    for name, column_type in SUMMARY:
        op.add_column("machines", sa.Column(name, column_type, nullable=True))
    op.execute(
        """
        UPDATE machines SET
            facts_hostname = left(facts ->> 'hostname', 200),
            facts_os_id = left(facts -> 'os' ->> 'id', 64),
            facts_os_version_id = left(facts -> 'os' ->> 'version_id', 64),
            facts_arch = left(facts ->> 'arch', 32)
        WHERE facts IS NOT NULL
        """
    )


def downgrade() -> None:
    for name, _ in reversed(SUMMARY):
        op.drop_column("machines", name)
    op.drop_index("ix_blobs_touched_at", table_name="blobs")
    op.drop_table("blobs")
