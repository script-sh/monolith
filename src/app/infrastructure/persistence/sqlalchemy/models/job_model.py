from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class JobModel(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("kind IN ('apply', 'check', 'inspect', 'reboot')", name="kind"),
        CheckConstraint(
            "state IN ('queued', 'running', 'awaiting_reboot', 'finished', 'cancelled', 'expired')",
            name="state",
        ),
        CheckConstraint("outcome IN ('ok', 'failed', 'clean', 'drift')", name="outcome"),
        CheckConstraint(
            "(kind IN ('apply', 'check')) = (version_id IS NOT NULL AND playbook_id IS NOT NULL)",
            name="version_by_kind",
        ),
        CheckConstraint("attempt BETWEEN 0 AND 2", name="attempt"),
        CheckConstraint("exit_code BETWEEN 0 AND 255", name="exit_code"),
        CheckConstraint(
            "(state = 'finished') = (outcome IS NOT NULL)", name="outcome_when_finished"
        ),
        CheckConstraint(
            "num_nonnulls(requested_by_user_id, requested_by_operator_id) <= 1",
            name="one_requester",
        ),
        Index("ix_jobs_operator", "requested_by_operator_id", "created_at"),
        Index(
            "uq_jobs_running",
            "machine_id",
            unique=True,
            postgresql_where=text("state IN ('running', 'awaiting_reboot')"),
        ),
        Index(
            "uq_jobs_queued_inspect",
            "machine_id",
            text("((params::jsonb)->>'inspection')"),
            unique=True,
            postgresql_where=text("kind = 'inspect' AND state = 'queued'"),
        ),
        Index(
            "uq_jobs_queued_reboot",
            "machine_id",
            unique=True,
            postgresql_where=text("kind = 'reboot' AND state = 'queued'"),
        ),
        Index(
            "ix_jobs_awaiting", "lease_until", postgresql_where=text("state = 'awaiting_reboot'")
        ),
        Index("ix_jobs_result_hash", "result_hash"),
        Index(
            "uq_jobs_queued",
            "machine_id",
            "playbook_id",
            "kind",
            unique=True,
            postgresql_where=text("state = 'queued'"),
        ),
        Index(
            "ix_jobs_claim", "machine_id", "created_at", postgresql_where=text("state = 'queued'")
        ),
        Index("ix_jobs_lease", "lease_until", postgresql_where=text("state = 'running'")),
        Index("ix_jobs_expiry", "expires_at", postgresql_where=text("state = 'queued'")),
        Index("ix_jobs_playbook", "playbook_id", text("created_at DESC")),
        Index("ix_jobs_machine", "machine_id", text("created_at DESC")),
        Index("ix_jobs_dispatch", "dispatch_id"),
        Index("ix_jobs_created", "created_at"),
        Index("ix_jobs_log_hash", "log_hash"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    machine_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("machines.id", ondelete="CASCADE"), nullable=False
    )
    playbook_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbooks.id", ondelete="CASCADE"), nullable=True
    )
    version_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbook_versions.id", ondelete="CASCADE"), nullable=True
    )
    dispatch_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    requested_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    requested_by_operator_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("operators.id", ondelete="SET NULL")
    )
    change_request_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("change_requests.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    outcome: Mapped[str | None] = mapped_column(String(8))
    attempt: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    lease_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_code: Mapped[int | None] = mapped_column(SmallInteger)
    error: Mapped[str | None] = mapped_column(String(500))
    steps: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    steps_rejected: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    log_hash: Mapped[str | None] = mapped_column(String(64))
    signature: Mapped[str | None] = mapped_column(Text)
    params: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'{}'"))
    result_hash: Mapped[str | None] = mapped_column(String(64))
    claim_boot_id: Mapped[str | None] = mapped_column(String(64))
