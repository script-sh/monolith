"""playbook tags and version pull stats

Revision ID: e41d7a9c2f58
Revises: 9b2e4c7d1a30
Create Date: 2026-10-30 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e41d7a9c2f58"
down_revision: str | None = "9b2e4c7d1a30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Both cascade from the row they describe, so the purge's plain DELETE of a private
    playbook and its versions cannot be failed by a tag or a counter - `INSIGHTS_SPEC.md`."""
    op.create_table(
        "playbook_tags",
        sa.Column("playbook_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("tag", sa.String(length=32), nullable=False),
        sa.CheckConstraint(
            "tag ~ '^[a-z0-9][a-z0-9-]{0,31}$'", name=op.f("ck_playbook_tags_tag_format")
        ),
        sa.ForeignKeyConstraint(
            ["playbook_id"],
            ["playbooks.id"],
            name=op.f("fk_playbook_tags_playbook_id_playbooks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("playbook_id", "tag", name=op.f("pk_playbook_tags")),
    )
    op.create_table(
        "version_pull_stats",
        sa.Column("version_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("pull_count", sa.BigInteger(), nullable=False),
        sa.Column("last_pulled_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "pull_count > 0", name=op.f("ck_version_pull_stats_pull_count_positive")
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["playbook_versions.id"],
            name=op.f("fk_version_pull_stats_version_id_playbook_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("version_id", name=op.f("pk_version_pull_stats")),
    )


def downgrade() -> None:
    """Loses every tag and every count. Nothing reads either to make an access decision."""
    op.drop_table("version_pull_stats")
    op.drop_table("playbook_tags")
