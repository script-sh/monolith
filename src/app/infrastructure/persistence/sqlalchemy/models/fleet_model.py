from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    REAL,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class MachineModel(Base):
    """`FLEET_SPEC.md` E1. Cascades with its workspace; outlives the token it enrolled with, whose
    loss only disables it (E4)."""

    __tablename__ = "machines"
    __table_args__ = (
        CheckConstraint("length(credential_hash) = 64", name="credential_hash_is_sha256"),
        Index("ix_machines_workspace_id_revoked_at", "workspace_id", "revoked_at"),
        Index("ix_machines_labels", "labels", postgresql_using="gin"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    labels: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False)
    token_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("machine_tokens.id", ondelete="SET NULL")
    )
    credential_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    credential_prefix: Mapped[str] = mapped_column(String(12), nullable=False)
    enrolled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_address: Mapped[str | None] = mapped_column(INET)
    agent_version: Mapped[str | None] = mapped_column(String(64))
    facts_hash: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("blobs.hash", ondelete="RESTRICT"), index=True
    )
    facts_volatile: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    facts_hostname: Mapped[str | None] = mapped_column(String(200))
    facts_os_id: Mapped[str | None] = mapped_column(String(64))
    facts_os_version_id: Mapped[str | None] = mapped_column(String(64))
    facts_arch: Mapped[str | None] = mapped_column(String(32))
    facts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    jobs_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    agent_protocol: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("1")
    )
    heartbeat_seconds: Mapped[int | None] = mapped_column(SmallInteger)
    agent_capabilities: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), nullable=False, server_default=text("'{}'")
    )
    boot_id: Mapped[str | None] = mapped_column(String(64))
    boot_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metrics_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cpu_now: Mapped[float | None] = mapped_column(REAL)
    mem_used_now_mb: Mapped[int | None] = mapped_column(Integer)
    mem_total_now_mb: Mapped[int | None] = mapped_column(Integer)
    disk_max_used_percent: Mapped[float | None] = mapped_column(REAL)
    inventory_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
