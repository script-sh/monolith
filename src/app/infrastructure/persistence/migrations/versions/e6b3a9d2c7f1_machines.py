"""machine tokens and the pull audit

Revision ID: e6b3a9d2c7f1
Revises: d2f8b6a4c1e9
Create Date: 2026-10-31 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "e6b3a9d2c7f1"
down_revision: str | None = "d2f8b6a4c1e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = "('member', 'machine', 'anonymous')"


def _origin_columns(table: str) -> None:
    op.add_column(table, sa.Column("user_id", sa.BigInteger(), nullable=True))
    op.add_column(table, sa.Column("api_token_id", sa.BigInteger(), nullable=True))
    op.add_column(table, sa.Column("machine_token_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        op.f(f"fk_{table}_user_id_users"), table, "users", ["user_id"], ["id"], ondelete="SET NULL"
    )
    op.create_foreign_key(
        op.f(f"fk_{table}_api_token_id_api_tokens"),
        table,
        "api_tokens",
        ["api_token_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f(f"fk_{table}_machine_token_id_machine_tokens"),
        table,
        "machine_tokens",
        ["machine_token_id"],
        ["id"],
        ondelete="SET NULL",
    )


def upgrade() -> None:
    """`MACHINES_SPEC.md` M2, M3, M11, M14. Existing run reports are keyed by their address, and
    those on playbooks that are public today keep only their network - the rule a new anonymous
    report follows, applied to the history that predates it."""
    op.create_table(
        "machine_tokens",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("prefix", sa.String(length=12), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("all_playbooks", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "length(token_hash) = 64", name=op.f("ck_machine_tokens_token_hash_is_sha256")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_machine_tokens_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_machine_tokens_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_machine_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_machine_tokens_token_hash")),
    )
    op.create_index(
        "ix_machine_tokens_workspace_id_created_at",
        "machine_tokens",
        ["workspace_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "machine_token_playbooks",
        sa.Column("token_id", sa.BigInteger(), nullable=False),
        sa.Column("playbook_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["token_id"],
            ["machine_tokens.id"],
            name=op.f("fk_machine_token_playbooks_token_id_machine_tokens"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["playbook_id"],
            ["playbooks.id"],
            name=op.f("fk_machine_token_playbooks_playbook_id_playbooks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("token_id", "playbook_id", name=op.f("pk_machine_token_playbooks")),
    )
    op.create_index(
        "ix_machine_token_playbooks_playbook_id",
        "machine_token_playbooks",
        ["playbook_id"],
        unique=False,
    )
    op.create_table(
        "pull_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("playbook_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("pulled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("identity_key", sa.String(length=80), nullable=False),
        sa.Column("client_ip", postgresql.INET(), nullable=True),
        sa.Column("user_agent", sa.String(length=200), nullable=True),
        sa.Column("cached", sa.Boolean(), nullable=False),
        sa.CheckConstraint(f"kind IN {KINDS}", name=op.f("ck_pull_events_kind_known")),
        sa.ForeignKeyConstraint(
            ["playbook_id"],
            ["playbooks.id"],
            name=op.f("fk_pull_events_playbook_id_playbooks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["playbook_versions.id"],
            name=op.f("fk_pull_events_version_id_playbook_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pull_events")),
    )
    _origin_columns("pull_events")
    op.create_index(
        "ix_pull_events_playbook_id_pulled_at",
        "pull_events",
        ["playbook_id", "pulled_at"],
        unique=False,
    )
    op.create_index(
        "ix_pull_events_playbook_id_identity_key",
        "pull_events",
        ["playbook_id", "identity_key", "pulled_at"],
        unique=False,
    )
    op.create_index("ix_pull_events_pulled_at", "pull_events", ["pulled_at"], unique=False)

    op.add_column("version_runs", sa.Column("identity_kind", sa.String(length=10), nullable=True))
    op.add_column("version_runs", sa.Column("identity_key", sa.String(length=80), nullable=True))
    _origin_columns("version_runs")
    op.execute(
        """
        UPDATE version_runs AS r
        SET client_ip = network(set_masklen(
            r.client_ip, CASE WHEN family(r.client_ip) = 4 THEN 24 ELSE 48 END
        ))
        FROM playbook_versions AS v
        JOIN playbooks AS p ON p.id = v.playbook_id
        WHERE v.id = r.version_id AND p.visibility = 'public' AND r.client_ip IS NOT NULL
        """
    )
    op.execute(
        """
        UPDATE version_runs
        SET identity_kind = 'anonymous',
            identity_key = 'ip:' || COALESCE(
                CASE WHEN masklen(client_ip) IN (32, 128) THEN host(client_ip)
                     ELSE text(client_ip) END,
                'unknown'
            )
        """
    )
    op.alter_column("version_runs", "identity_kind", nullable=False)
    op.alter_column("version_runs", "identity_key", nullable=False)
    op.create_check_constraint(
        op.f("ck_version_runs_identity_kind_known"), "version_runs", f"identity_kind IN {KINDS}"
    )
    op.create_index(
        "ix_version_runs_identity_key_reported_at",
        "version_runs",
        ["identity_key", "reported_at"],
        unique=False,
    )


def downgrade() -> None:
    """Machine tokens and the audit are lost; truncated addresses stay truncated."""
    op.drop_index("ix_version_runs_identity_key_reported_at", table_name="version_runs")
    op.drop_constraint(op.f("ck_version_runs_identity_kind_known"), "version_runs", type_="check")
    for column in ("machine_token_id", "api_token_id", "user_id", "identity_key", "identity_kind"):
        op.drop_column("version_runs", column)
    op.drop_index("ix_pull_events_pulled_at", table_name="pull_events")
    op.drop_index("ix_pull_events_playbook_id_identity_key", table_name="pull_events")
    op.drop_index("ix_pull_events_playbook_id_pulled_at", table_name="pull_events")
    op.drop_table("pull_events")
    op.drop_index("ix_machine_token_playbooks_playbook_id", table_name="machine_token_playbooks")
    op.drop_table("machine_token_playbooks")
    op.drop_index("ix_machine_tokens_workspace_id_created_at", table_name="machine_tokens")
    op.drop_table("machine_tokens")
