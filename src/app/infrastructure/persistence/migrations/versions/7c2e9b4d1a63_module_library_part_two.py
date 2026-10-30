"""module library part two: group, assert, cron, template

Revision ID: 7c2e9b4d1a63
Revises: 5d8a1c3e7f20
Create Date: 2026-10-30 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7c2e9b4d1a63"
down_revision: str | None = "5d8a1c3e7f20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_MODULES = ("group", "assert", "cron", "template")


def upgrade() -> None:
    """The `modules` rows must equal `ModuleName`; an integration test asserts it."""
    op.bulk_insert(
        sa.table("modules", sa.column("name", sa.String)),
        [{"name": name} for name in NEW_MODULES],
    )


def downgrade() -> None:
    """Refused by the foreign key once a step of one of these modules is stored, deliberately."""
    op.execute(
        sa.text("DELETE FROM modules WHERE name = ANY(:names)").bindparams(
            names=list(NEW_MODULES)
        )
    )
