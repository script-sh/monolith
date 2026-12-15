from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class MachineInventoryModel(Base):
    __tablename__ = "machine_inventories"

    machine_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("machines.id", ondelete="CASCADE"), primary_key=True
    )
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    inventory_hash: Mapped[str] = mapped_column(
        String(64), ForeignKey("blobs.hash", ondelete="RESTRICT"), nullable=False, index=True
    )
    previous_scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    previous_hash: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("blobs.hash", ondelete="RESTRICT"), index=True
    )
    scanned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    counts: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    errors: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class MachineInventoryItemModel(Base):
    __tablename__ = "machine_inventory_items"
    __table_args__ = (
        PrimaryKeyConstraint("machine_id", "kind", "name", "version", "location"),
        Index("ix_machine_inventory_items_workspace_kind_name", "workspace_id", "kind", "name"),
        Index(
            "ix_machine_inventory_items_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )

    machine_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("machines.id", ondelete="CASCADE"), nullable=False
    )
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    location: Mapped[str] = mapped_column(String(300), nullable=False, server_default="")
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


class MachineRecommendationModel(Base):
    __tablename__ = "machine_recommendations"
    __table_args__ = (
        PrimaryKeyConstraint("machine_id", "rule", "subject"),
        Index("ix_machine_recommendations_workspace_rule", "workspace_id", "rule"),
    )

    machine_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("machines.id", ondelete="CASCADE"), nullable=False
    )
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    rule: Mapped[str] = mapped_column(String(32), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    grp: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[str] = mapped_column(String(8), nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    step: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    saves_mb: Mapped[int | None] = mapped_column(Integer)
    evidence_key: Mapped[str] = mapped_column(String(64), nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RecommendationDismissalModel(Base):
    __tablename__ = "recommendation_dismissals"
    __table_args__ = (PrimaryKeyConstraint("machine_id", "rule", "subject"),)

    machine_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("machines.id", ondelete="CASCADE"), nullable=False
    )
    rule: Mapped[str] = mapped_column(String(32), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    evidence_key: Mapped[str] = mapped_column(String(64), nullable=False)
    dismissed_by: Mapped[int | None] = mapped_column(BigInteger)
    reason: Mapped[str | None] = mapped_column(String(500))
    dismissed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MachineHealthDailyModel(Base):
    __tablename__ = "machine_health_daily"
    __table_args__ = (
        PrimaryKeyConstraint("machine_id", "day"),
        Index("ix_machine_health_daily_workspace_day", "workspace_id", "day"),
    )

    machine_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("machines.id", ondelete="CASCADE"), nullable=False
    )
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    categories: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class MachineChangeModel(Base):
    __tablename__ = "machine_changes"
    __table_args__ = (
        UniqueConstraint(
            "machine_id", "inventory_hash", "kind", "subject", name="uq_machine_changes_scan"
        ),
        CheckConstraint(
            "attribution IN ('managed', 'managed_indirect', 'unmanaged')",
            name="ck_machine_changes_attribution",
        ),
        Index("ix_machine_changes_machine_at", "machine_id", "at"),
        Index("ix_machine_changes_workspace_at", "workspace_id", "at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    machine_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("machines.id", ondelete="CASCADE"), nullable=False
    )
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    inventory_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    subject: Mapped[str] = mapped_column(String(300), nullable=False)
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    attribution: Mapped[str] = mapped_column(String(16), nullable=False)
    job_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    version_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    approved_by: Mapped[int | None] = mapped_column(BigInteger)
    severity: Mapped[str] = mapped_column(String(10), nullable=False, server_default="info")
