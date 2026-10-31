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
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class VersionRunModel(Base):
    """`RUN_HISTORY_SPEC.md` H10. Cascades with the version, which cascades with the playbook,
    so the purge's plain DELETE of a private playbook takes its runs with it."""

    __tablename__ = "version_runs"
    __table_args__ = (
        CheckConstraint("status IN ('ok', 'failed', 'clean', 'drift')", name="status_known"),
        CheckConstraint("step >= 0 AND step <= total", name="step_within_total"),
        CheckConstraint(
            "identity_kind IN ('member', 'machine', 'anonymous')", name="identity_kind_known"
        ),
        Index("ix_version_runs_version_id_reported_at", "version_id", "reported_at"),
        Index("ix_version_runs_identity_key_reported_at", "identity_key", "reported_at"),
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
    # DRIFT_SPEC D5: the steps a check found would change, and the ones it could not check.
    drifted: Mapped[list[int]] = mapped_column(
        ARRAY(SmallInteger), nullable=False, server_default=text("'{}'")
    )
    unchecked: Mapped[list[int]] = mapped_column(
        ARRAY(SmallInteger), nullable=False, server_default=text("'{}'")
    )
    # VULNERABILITIES_SPEC V1: [[source package, version], ...] as the machine reported them.
    packages: Mapped[list[list[str]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    reported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # `MACHINES_SPEC.md` M14: the same identity a pull records, so one timeline joins both.
    identity_kind: Mapped[str] = mapped_column(String(10), nullable=False)
    identity_key: Mapped[str] = mapped_column(String(80), nullable=False)
    user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    api_token_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("api_tokens.id", ondelete="SET NULL")
    )
    machine_token_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("machine_tokens.id", ondelete="SET NULL")
    )
