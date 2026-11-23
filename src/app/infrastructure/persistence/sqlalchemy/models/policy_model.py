from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import CIDR, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class WorkspacePolicyModel(Base):
    """`POLICIES_SPEC.md` P2, P5. One row per workspace, written on the first change; no row is
    the default policy."""

    __tablename__ = "workspace_policies"
    __table_args__ = (
        CheckConstraint("analysis_gate IN ('off', 'high', 'critical')", name="analysis_gate_known"),
    )

    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    denylist: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    analysis_gate: Mapped[str] = mapped_column(String(10), nullable=False)
    four_eyes: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    operators_frozen: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    assistant_off: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    assistant_person_daily_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, server_default=text("5.00")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class WorkspaceIpRuleModel(Base):
    """`POLICIES_SPEC.md` P1, the workspace-wide sibling of `playbook_ip_rules`."""

    __tablename__ = "workspace_ip_rules"
    __table_args__ = (
        CheckConstraint("mode IN ('allow', 'deny')", name="mode_known"),
        UniqueConstraint("workspace_id", "mode", "cidr"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    mode: Mapped[str] = mapped_column(String(5), nullable=False)
    cidr: Mapped[str] = mapped_column(CIDR, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class VersionLimitsModel(Base):
    """`POLICIES_SPEC.md` P8, P9. A version is immutable; how long its link lives is not, so the
    limits sit beside it rather than on it."""

    __tablename__ = "version_limits"
    __table_args__ = (
        CheckConstraint("max_pulls IS NULL OR max_pulls >= 1", name="max_pulls_positive"),
        CheckConstraint("pulls_used >= 0", name="pulls_used_non_negative"),
    )

    version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbook_versions.id", ondelete="CASCADE"), primary_key=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    max_pulls: Mapped[int | None] = mapped_column(BigInteger)
    pulls_used: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))


class VersionReleaseModel(Base):
    """`POLICIES_SPEC.md` P6: an admin's override of the analysis gate for one version."""

    __tablename__ = "version_releases"

    version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbook_versions.id", ondelete="CASCADE"), primary_key=True
    )
    released_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    released_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WorkspaceEventModel(Base):
    """`POLICIES_SPEC.md` P11: insert-only, pruned after a year."""

    __tablename__ = "workspace_events"
    __table_args__ = (
        Index("ix_workspace_events_workspace_id_created_at", "workspace_id", "created_at"),
        Index("ix_workspace_events_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    actor_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class VersionApprovalModel(Base):
    """`FOUR_EYES_SPEC.md` F3. No row is a version minted without four-eyes."""

    __tablename__ = "version_approvals"
    __table_args__ = (
        CheckConstraint("state IN ('pending', 'approved', 'rejected')", name="state_known"),
        Index("ix_version_approvals_state", "state"),
    )

    version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbook_versions.id", ondelete="CASCADE"), primary_key=True
    )
    state: Mapped[str] = mapped_column(String(10), nullable=False)
    requested_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(String(500))
