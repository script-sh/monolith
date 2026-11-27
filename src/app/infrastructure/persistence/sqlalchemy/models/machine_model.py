from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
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
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base

ORIGIN_KINDS = "('member', 'machine', 'anonymous')"
TOKEN_PURPOSES = "('manual', 'onboarding')"


class MachineTokenModel(Base):
    """`MACHINES_SPEC.md` M2: cascades with its workspace, outlives whoever created it."""

    __tablename__ = "machine_tokens"
    __table_args__ = (
        CheckConstraint("length(token_hash) = 64", name="token_hash_is_sha256"),
        CheckConstraint(f"purpose IN {TOKEN_PURPOSES}", name="purpose_known"),
        CheckConstraint("enrollments_left >= 0", name="enrollments_left_not_negative"),
        Index("ix_machine_tokens_workspace_id_created_at", "workspace_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    prefix: Mapped[str] = mapped_column(String(12), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    all_playbooks: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enroll_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enrollments_left: Mapped[int | None] = mapped_column(SmallInteger)
    purpose: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'manual'")
    )
    agent_labels: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )


class MachineTokenPlaybookModel(Base):
    __tablename__ = "machine_token_playbooks"
    __table_args__ = (Index("ix_machine_token_playbooks_playbook_id", "playbook_id"),)

    token_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("machine_tokens.id", ondelete="CASCADE"), primary_key=True
    )
    playbook_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbooks.id", ondelete="CASCADE"), primary_key=True
    )


class PullEventModel(Base):
    """`MACHINES_SPEC.md` M11. `identity_key` is written once and never recomputed, so a token
    deleted later still groups its history; the foreign keys only feed the labels."""

    __tablename__ = "pull_events"
    __table_args__ = (
        CheckConstraint(f"kind IN {ORIGIN_KINDS}", name="kind_known"),
        Index("ix_pull_events_playbook_id_pulled_at", "playbook_id", "pulled_at"),
        Index(
            "ix_pull_events_playbook_id_identity_key", "playbook_id", "identity_key", "pulled_at"
        ),
        Index("ix_pull_events_pulled_at", "pulled_at"),
        Index("ix_pull_events_identity_key_pulled_at", "identity_key", "pulled_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    playbook_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbooks.id", ondelete="CASCADE"), nullable=False
    )
    version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbook_versions.id", ondelete="CASCADE"), nullable=False
    )
    pulled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    identity_key: Mapped[str] = mapped_column(String(80), nullable=False)
    user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    api_token_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("api_tokens.id", ondelete="SET NULL")
    )
    machine_token_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("machine_tokens.id", ondelete="SET NULL")
    )
    client_ip: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None] = mapped_column(String(200))
    cached: Mapped[bool] = mapped_column(Boolean, nullable=False)
