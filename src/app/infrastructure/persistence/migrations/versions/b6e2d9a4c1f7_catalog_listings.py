"""public catalog listings

Revision ID: b6e2d9a4c1f7
Revises: a3d8f1c6e9b2
Create Date: 2026-10-31 19:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b6e2d9a4c1f7"
down_revision: str | None = "a3d8f1c6e9b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """`CATALOG_SPEC.md` L1. A new table only: nothing is listed until its owner lists it."""
    op.create_table(
        "catalog_listings",
        sa.Column("playbook_id", sa.Uuid(), nullable=False),
        sa.Column("listed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("listed_by", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(
            ["playbook_id"],
            ["playbooks.id"],
            name=op.f("fk_catalog_listings_playbook_id_playbooks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["listed_by"],
            ["users.id"],
            name=op.f("fk_catalog_listings_listed_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("playbook_id", name=op.f("pk_catalog_listings")),
    )


def downgrade() -> None:
    op.drop_table("catalog_listings")
