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
    script: Mapped[str] = mapped_column(Text, nullable=False, deferred=True)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    # Also the ETag, so a caller can compare it without reading the body again.
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    compiler_version: Mapped[int] = mapped_column(Integer, nullable=False)
    gate_version: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
