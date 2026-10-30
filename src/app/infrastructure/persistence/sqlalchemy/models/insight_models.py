from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class PlaybookTagModel(Base):
    """`ON DELETE CASCADE` for the same reason as the IP rules: the purge hard-deletes private
    playbooks with a plain DELETE, and one tag must not be able to fail it.

    The CHECK repeats the domain's rule so that a row written around the application still
    cannot hold a tag no filter could ever be typed for.
    """

    __tablename__ = "playbook_tags"
    __table_args__ = (CheckConstraint("tag ~ '^[a-z0-9][a-z0-9-]{0,31}$'", name="tag_format"),)

    playbook_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbooks.id", ondelete="CASCADE"), primary_key=True
    )
    tag: Mapped[str] = mapped_column(String(32), primary_key=True)


class VersionPullStatsModel(Base):
    """One row per version that has ever been pulled, upserted in place. A row per pull would
    be an audit log, which is a separate decision with a retention policy of its own."""

    __tablename__ = "version_pull_stats"
    __table_args__ = (CheckConstraint("pull_count > 0", name="pull_count_positive"),)

    version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("playbook_versions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    pull_count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_pulled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
