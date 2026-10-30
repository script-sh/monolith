"""module library: file, line_in_file, service, user, download, sysctl

Revision ID: 5d8a1c3e7f20
Revises: e41d7a9c2f58
Create Date: 2026-10-30 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5d8a1c3e7f20"
down_revision: str | None = "e41d7a9c2f58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_MODULES = ("file", "line_in_file", "service", "user", "download", "sysctl")


def upgrade() -> None:
    """The `modules` rows must equal `ModuleName`; an integration test asserts it, so a member
    added without this seed fails in CI rather than on the first step that uses it."""
    op.bulk_insert(
        sa.table("modules", sa.column("name", sa.String)),
        [{"name": name} for name in NEW_MODULES],
    )


def downgrade() -> None:
    """Refused by the foreign key once a step of one of these modules is stored - deliberately:
    deleting the steps would orphan every version that references them."""
    op.execute(
        sa.text("DELETE FROM modules WHERE name = ANY(:names)").bindparams(
            names=list(NEW_MODULES)
        )
    )
