from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class CompiledScriptModel(Base):
    """One row per version, written when the gate passes and never updated afterwards.

    The foreign key is a plain one: only `playbooks.current_version_id` is deferred, and only
    because that reference is circular. So this row has to be inserted after the version row
    exists, which is why the use cases write it last rather than alongside.
    """

    __tablename__ = "compiled_scripts"
    __table_args__ = (CheckConstraint("byte_size >= 0", name="byte_size_non_negative"),)

    version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("playbook_versions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    # Also the ETag, so a caller can compare it without reading the body again.
    content_hash: Mapped[str] = mapped_column(
        String(64), ForeignKey("blobs.hash", ondelete="RESTRICT"), nullable=False, index=True
    )
    compiler_version: Mapped[int] = mapped_column(Integer, nullable=False)
    gate_version: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class VersionSignatureModel(Base):
    """`SIGNED_SCRIPTS_SPEC.md` S11: one minisign signature per servable version, written once when
    the version becomes servable. Insert-only like `compiled_scripts`; the runtime role holds
    INSERT and SELECT on it."""

    __tablename__ = "version_signatures"

    version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("playbook_versions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    key_id: Mapped[str] = mapped_column(String(16), nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
