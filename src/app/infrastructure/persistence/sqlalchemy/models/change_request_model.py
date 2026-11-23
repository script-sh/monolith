from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class ChangeRequestModel(Base):
    __tablename__ = "change_requests"
    __table_args__ = (
        CheckConstraint(
            "state IN ('pending', 'approved', 'rejected', 'withdrawn', 'superseded')",
            name="state",
        ),
        CheckConstraint(
            "rollout_state IN ('none', 'waiting', 'dispatched', 'cancelled', 'failed')",
            name="rollout_state",
        ),
        CheckConstraint(
            "(kind = 'change' AND playbook_id IS NOT NULL AND base_version_id IS NOT NULL) "
            "OR (kind = 'create' AND base_version_id IS NULL AND title IS NOT NULL)",
            name="kind_target",
        ),
        Index("ix_change_requests_workspace", "workspace_id", "state", text("created_at DESC")),
        Index("ix_change_requests_operator", "operator_id", "state"),
        Index(
            "ix_change_requests_waiting",
            "version_id",
            postgresql_where=text("rollout_state = 'waiting'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    operator_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("operators.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False, server_default="change")
    title: Mapped[str | None] = mapped_column(String(200))
    playbook_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbooks.id", ondelete="CASCADE")
    )
    base_version_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbook_versions.id", ondelete="CASCADE")
    )
    restored_from_version_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbook_versions.id", ondelete="SET NULL")
    )
    steps: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    rollout: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    provenance: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    rationale: Mapped[str] = mapped_column(String(2000), nullable=False)
    state: Mapped[str] = mapped_column(String(12), nullable=False)
    superseded_by: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("change_requests.id", ondelete="SET NULL")
    )
    decided_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(String(500))
    version_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbook_versions.id", ondelete="SET NULL")
    )
    rollout_state: Mapped[str] = mapped_column(String(12), nullable=False)
    rollout_reason: Mapped[str | None] = mapped_column(String(200))
    dispatch_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    requested_for_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
