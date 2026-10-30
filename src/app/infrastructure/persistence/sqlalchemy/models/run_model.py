from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class VersionRunModel(Base):
    """`RUN_HISTORY_SPEC.md` H10. Cascades with the version, which cascades with the playbook,
    so the purge's plain DELETE of a private playbook takes its runs with it."""

    __tablename__ = "version_runs"
    __table_args__ = (
        CheckConstraint("status IN ('ok', 'failed')", name="status_known"),
        CheckConstraint("step >= 0 AND step <= total", name="step_within_total"),
        Index("ix_version_runs_version_id_reported_at", "version_id", "reported_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("playbook_versions.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(8), nullable=False)
    step: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    total: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    exit_code: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    seconds: Mapped[int] = mapped_column(BigInteger, nullable=False)
    os: Mapped[str | None] = mapped_column(String(64), nullable=True)
    client_ip: Mapped[str | None] = mapped_column(INET, nullable=True)
    reported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
