from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base

_TARGETS_CHECK = (
    "cardinality(targets) >= 1 AND targets <@ ARRAY['ubuntu', 'debian', 'alpine']::varchar[]"
)


class PlaybookModel(Base):
    __tablename__ = "playbooks"
    __table_args__ = (
        # NOT NULL excludes NULL and nothing else, which is not a partition. The purge job
        # splits every departing user's playbooks on this column, and a third value would
        # match neither branch, leave a row referencing the user, and wedge the sweep
        # permanently on the NO ACTION foreign key below. The column has exactly two values
        # and no API surface, so unlike os_target there is no future value to accommodate.
        CheckConstraint("visibility IN ('public', 'private')", name="visibility"),
        CheckConstraint(_TARGETS_CHECK, name="targets"),
        # Not partial, deliberately: the owner listing filters deleted_at IS NULL but the
        # purge must see soft-deleted rows too, and a partial index would degrade it to a
        # sequential scan on the largest table in the system.
        Index("ix_playbooks_user_id_created_at", "user_id", text("created_at DESC")),
        Index("ix_playbooks_workspace_id_updated_at", "workspace_id", text("updated_at DESC")),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    # Eight base62 characters from a CSPRNG (`ShortId`), one namespace across playbooks and
    # versions. The default is the migration's `scriptsh_short_id()`, for the backfill and for rows
    # an older image inserts during a rollout; this code always supplies its own.
    short_id: Mapped[str] = mapped_column(
        String(8), nullable=False, unique=True, server_default=text("scriptsh_short_id()")
    )
    # Cascades: an organisation is purged with everything in it (WORKSPACES_SPEC K14). The
    # author column below keeps its loud NO ACTION, since a person leaving is a different event.
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    # The author (K3). No ON DELETE action, deliberately the opposite of refresh_tokens: a
    # CASCADE would silently delete the content the ghost reassignment exists to preserve, so a
    # forgotten case in the purge job must be a loud foreign-key violation instead.
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    # Defaults for the NEXT mint, not properties of the playbook: each version freezes its
    # own copy, so editing these changes nothing about an already-issued link.
    os_target: Mapped[str | None] = mapped_column(String(30))
    targets: Mapped[list[str]] = mapped_column(ARRAY(String(30)), nullable=False)
    context: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    visibility: Mapped[str] = mapped_column(
        String(10), nullable=False, server_default=text("'public'")
    )
    # Default false so that deploying the pull endpoint does not turn every playbook id ever
    # issued into a live moving URL.
    latest_link_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    # NOT NULL behind a deferred foreign key: a playbook with no version never exists, and
    # deferring is what lets both rows be written in one transaction despite the circular
    # reference. The alternative - a nullable column defended only by application code -
    # leaks a `uuid | None` that cannot occur into every mapper and response schema.
    current_version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        # use_alter: the reference between these two tables is circular, so this constraint
        # has to be emitted after both exist - which is exactly what the migration does by
        # hand. Without it SQLAlchemy cannot sort the tables and drops the cycle silently.
        ForeignKey(
            "playbook_versions.id",
            deferrable=True,
            initially="DEFERRED",
            use_alter=True,
            name="fk_playbooks_current_version_id_playbook_versions",
        ),
        nullable=False,
    )
    # FORK_SPEC K5. use_alter for the same cycle as current_version_id; SET NULL so purging the
    # source never blocks on, or deletes, somebody's fork of it.
    forked_from_version_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "playbook_versions.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_playbooks_forked_from_version_id_playbook_versions",
        ),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PlaybookVersionModel(Base):
    """Immutable once written. revoked_at is a kill switch, not an edit."""

    __tablename__ = "playbook_versions"
    __table_args__ = (
        CheckConstraint("version_number >= 1", name="version_number_positive"),
        CheckConstraint(_TARGETS_CHECK, name="targets"),
        UniqueConstraint("playbook_id", "version_number"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    # Eight base62 characters from a CSPRNG (`ShortId`), one namespace across playbooks and
    # versions. The default is the migration's `scriptsh_short_id()`, for the backfill and for rows
    # an older image inserts during a rollout; this code always supplies its own.
    short_id: Mapped[str] = mapped_column(
        String(8), nullable=False, unique=True, server_default=text("scriptsh_short_id()")
    )
    playbook_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("playbooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    os_target: Mapped[str | None] = mapped_column(String(30))
    targets: Mapped[list[str]] = mapped_column(ARRAY(String(30)), nullable=False)
    context: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # ROLLBACK_SPEC B5: history only. SET NULL, like a fork's source, so no purge waits on it.
    restored_from_version_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbook_versions.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PlaybookVersionStepModel(Base):
    """The ordered assembly. Primary key is (version_id, step_index), NOT (version_id,
    step_id): deduplication collapses identical payloads to one hash, so a version may
    legitimately run the same step twice and the index is what carries order and uniqueness."""

    __tablename__ = "playbook_version_steps"
    __table_args__ = (CheckConstraint("step_index >= 0", name="step_index_non_negative"),)

    version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("playbook_versions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    step_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    # No ON DELETE action: steps are global and shared, so deleting a version must never
    # take a CAS row with it.
    step_id: Mapped[str] = mapped_column(String(64), ForeignKey("steps.hash_id"), nullable=False)
    context: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
