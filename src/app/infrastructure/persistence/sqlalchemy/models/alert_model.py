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
    SmallInteger,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class AlertRuleModel(Base):
    __tablename__ = "alert_rules"
    __table_args__ = (
        CheckConstraint("operator IN ('>', '<')", name="operator"),
        CheckConstraint("severity IN ('info', 'warning', 'critical')", name="severity"),
        CheckConstraint("for_minutes BETWEEN 0 AND 1440", name="for_minutes_range"),
        CheckConstraint("metric = 'silent' OR for_minutes >= 1", name="for_minutes_needed"),
        CheckConstraint(
            "metric IN ('cpu', 'memory_percent', 'swap_mb', 'disk_percent', 'inodes_percent', "
            "'load_per_cpu', 'silent')",
            name="metric_known",
        ),
        Index("ix_alert_rules_workspace_id", "workspace_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    metric: Mapped[str] = mapped_column(String(32), nullable=False)
    operator: Mapped[str] = mapped_column(String(2), nullable=False)
    threshold: Mapped[float] = mapped_column(REAL, nullable=False)
    for_minutes: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    mount: Mapped[str | None] = mapped_column(String(200))
    selector: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    severity: Mapped[str] = mapped_column(String(10), nullable=False, server_default="warning")
    muted_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AlertStateModel(Base):
    __tablename__ = "alert_states"
    __table_args__ = (Index("ix_alert_states_machine_id", "machine_id"),)

    rule_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("alert_rules.id", ondelete="CASCADE"), primary_key=True
    )
    machine_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("machines.id", ondelete="CASCADE"), primary_key=True
    )
    pending_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    firing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_value: Mapped[float | None] = mapped_column(REAL)
