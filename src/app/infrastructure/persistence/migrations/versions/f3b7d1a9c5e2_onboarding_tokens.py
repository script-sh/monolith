"""machine tokens: an enrolment window and a purpose (ONBOARDING_PLAN O1)

Revision ID: f3b7d1a9c5e2
Revises: d2f6a9c3e7b1

Expand only: three nullable or defaulted columns, so every existing token keeps no window, no
enrolment limit and the purpose `manual`, and the previous image, which names none of them, runs
unchanged against the new schema.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f3b7d1a9c5e2"
down_revision: str | None = "d2f6a9c3e7b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "machine_tokens", sa.Column("enroll_until", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("machine_tokens", sa.Column("enrollments_left", sa.SmallInteger(), nullable=True))
    op.add_column(
        "machine_tokens",
        sa.Column(
            "purpose", sa.String(length=16), server_default=sa.text("'manual'"), nullable=False
        ),
    )
    op.create_check_constraint(
        op.f("ck_machine_tokens_purpose_known"),
        "machine_tokens",
        "purpose IN ('manual', 'onboarding')",
    )
    op.create_check_constraint(
        op.f("ck_machine_tokens_enrollments_left_not_negative"),
        "machine_tokens",
        "enrollments_left >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_machine_tokens_enrollments_left_not_negative"), "machine_tokens", type_="check"
    )
    op.drop_constraint(op.f("ck_machine_tokens_purpose_known"), "machine_tokens", type_="check")
    op.drop_column("machine_tokens", "purpose")
    op.drop_column("machine_tokens", "enrollments_left")
    op.drop_column("machine_tokens", "enroll_until")
