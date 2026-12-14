from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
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
