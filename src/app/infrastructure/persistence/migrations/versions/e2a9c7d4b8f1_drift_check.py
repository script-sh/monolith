"""a run can be a check: clean or drift, with the steps it found

Revision ID: e2a9c7d4b8f1
Revises: d8b3f6a1e2c7
Create Date: 2026-11-01 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "e2a9c7d4b8f1"
down_revision: str | None = "d8b3f6a1e2c7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """`DRIFT_SPEC.md` D5. Existing rows were ordinary runs: empty arrays."""
    for column in ("drifted", "unchecked"):
        op.add_column(
            "version_runs",
            sa.Column(
                column,
                postgresql.ARRAY(sa.SmallInteger()),
                server_default=sa.text("'{}'"),
                nullable=False,
            ),
        )
    op.drop_constraint(op.f("ck_version_runs_status_known"), "version_runs", type_="check")
    op.create_check_constraint(
        op.f("ck_version_runs_status_known"),
        "version_runs",
        "status IN ('ok', 'failed', 'clean', 'drift')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM version_runs WHERE status IN ('clean', 'drift')")
    op.drop_constraint(op.f("ck_version_runs_status_known"), "version_runs", type_="check")
    op.create_check_constraint(
        op.f("ck_version_runs_status_known"), "version_runs", "status IN ('ok', 'failed')"
    )
    op.drop_column("version_runs", "unchecked")
    op.drop_column("version_runs", "drifted")
