from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class OperatorModel(Base):
    __tablename__ = "operators"
    __table_args__ = (
        CheckConstraint("state IN ('active', 'paused', 'revoked')", name="state"),
        CheckConstraint("risk_ceiling IN ('read', 'propose', 'act')", name="risk_ceiling"),
        CheckConstraint("(state = 'revoked') = (revoked_at IS NOT NULL)", name="revoked_state"),
        CheckConstraint("kind IN ('external', 'assistant')", name="kind"),
        Index(
            "uq_operators_live_name",
            "workspace_id",
            text("lower(name)"),
            unique=True,
            postgresql_where=text("revoked_at IS NULL AND kind = 'external'"),
        ),
        Index(
            "uq_operators_live_assistant",
            "workspace_id",
            unique=True,
            postgresql_where=text("kind = 'assistant' AND revoked_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(10), nullable=False, server_default="external")
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    state: Mapped[str] = mapped_column(String(8), nullable=False)
    risk_ceiling: Mapped[str] = mapped_column(String(8), nullable=False)
    capabilities: Mapped[list[str] | None] = mapped_column(ARRAY(String(100)))
    selector: Mapped[dict[str, str] | None] = mapped_column(JSONB)
    playbook_ids: Mapped[list[UUID] | None] = mapped_column(ARRAY(Uuid(as_uuid=True)))
    limits: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OperatorKeyModel(Base):
    __tablename__ = "operator_keys"
    __table_args__ = (CheckConstraint("length(hash) = 64", name="hash_is_sha256"),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    operator_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("operators.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    prefix: Mapped[str] = mapped_column(String(12), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OperatorEventModel(Base):
    __tablename__ = "operator_events"
    __table_args__ = (
        CheckConstraint("outcome IN ('ok', 'refused', 'failed')", name="outcome"),
        Index("ix_operator_events_operator", "operator_id", text("created_at DESC")),
        {"postgresql_partition_by": "RANGE (created_at)"},
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True, server_default=func.now()
    )
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    operator_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    key_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    capability: Mapped[str] = mapped_column(String(100), nullable=False)
    risk: Mapped[str | None] = mapped_column(String(8))
    outcome: Mapped[str] = mapped_column(String(8), nullable=False)
    code: Mapped[str | None] = mapped_column(String(40))
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    session_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    machine_ids: Mapped[list[UUID] | None] = mapped_column(ARRAY(Uuid(as_uuid=True)))
