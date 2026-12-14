from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    REAL,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class MachineMetricsModel(Base):
    """`MACHINE_INSIGHT_PLAN` 3.2: one aggregate per heartbeat, by day, kept 48 hours."""

    __tablename__ = "machine_metrics"
    __table_args__ = (
        Index("ix_machine_metrics_machine_at", "machine_id", text("at DESC")),
        {"postgresql_partition_by": "RANGE (at)"},
    )

    machine_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("machines.id", ondelete="CASCADE"), primary_key=True
    )
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    interval_seconds: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    cpu_avg: Mapped[float | None] = mapped_column(REAL)
    cpu_max: Mapped[float | None] = mapped_column(REAL)
    load1: Mapped[float | None] = mapped_column(REAL)
    load5: Mapped[float | None] = mapped_column(REAL)
    load15: Mapped[float | None] = mapped_column(REAL)
    mem_used_mb: Mapped[int | None] = mapped_column(Integer)
    mem_used_max_mb: Mapped[int | None] = mapped_column(Integer)
    mem_cached_mb: Mapped[int | None] = mapped_column(Integer)
    mem_total_mb: Mapped[int | None] = mapped_column(Integer)
    swap_used_mb: Mapped[int | None] = mapped_column(Integer)
    disk_read_bps: Mapped[float | None] = mapped_column(Double)
    disk_write_bps: Mapped[float | None] = mapped_column(Double)
    net_rx_bps: Mapped[float | None] = mapped_column(Double)
    net_tx_bps: Mapped[float | None] = mapped_column(Double)
    processes: Mapped[int | None] = mapped_column(Integer)
    disks: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    cpu_per_core: Mapped[list[float] | None] = mapped_column(ARRAY(REAL))


class MachineMetrics5mModel(Base):
    __tablename__ = "machine_metrics_5m"
    __table_args__ = ({"postgresql_partition_by": "RANGE (bucket)"},)

    machine_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    bucket: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    samples: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    cpu_avg: Mapped[float | None] = mapped_column(REAL)
    cpu_max: Mapped[float | None] = mapped_column(REAL)
    cpu_p95: Mapped[float | None] = mapped_column(REAL)
    load1_avg: Mapped[float | None] = mapped_column(REAL)
    mem_used_avg_mb: Mapped[int | None] = mapped_column(Integer)
    mem_used_max_mb: Mapped[int | None] = mapped_column(Integer)
    mem_total_mb: Mapped[int | None] = mapped_column(Integer)
    swap_used_max_mb: Mapped[int | None] = mapped_column(Integer)
    disk_read_bps_avg: Mapped[float | None] = mapped_column(Double)
    disk_write_bps_avg: Mapped[float | None] = mapped_column(Double)
    net_rx_bps_avg: Mapped[float | None] = mapped_column(Double)
    net_tx_bps_avg: Mapped[float | None] = mapped_column(Double)
    disks_max: Mapped[dict[str, float]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
