"""compiled scripts and the opt-in latest link

Revision ID: 3f1c8ad04b72
Revises: c7a1f4e29b03
Create Date: 2026-10-17 20:40:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3f1c8ad04b72"
down_revision: str | None = "c7a1f4e29b03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """`compiled_scripts` is what makes a version servable: the gate stores the bytes it checked,
    and `/pull` reads them rather than compiling per request. A version minted before this table
    existed therefore has no row and cannot be served, which is how versions that were never
    checked stay unexecutable without anyone having to remember.

    `latest_link_enabled` defaults to false so that shipping the pull endpoint does not turn
    every playbook id ever issued into a live moving URL.
    """
    op.create_table(
        "compiled_scripts",
        sa.Column("version_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("script", sa.Text(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("compiler_version", sa.Integer(), nullable=False),
        sa.Column("gate_version", sa.String(length=200), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("byte_size >= 0", name=op.f("ck_compiled_scripts_byte_size_non_negative")),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["playbook_versions.id"],
            name=op.f("fk_compiled_scripts_version_id_playbook_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("version_id", name=op.f("pk_compiled_scripts")),
    )
    op.add_column(
        "playbooks",
        sa.Column(
            "latest_link_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    """Dropping the column loses which playbooks had opted in, and re-applying this migration
    defaults every one of them back to false - the fail-safe direction, and the reason the
    default is what it is."""
    op.drop_column("playbooks", "latest_link_enabled")
    op.drop_table("compiled_scripts")
