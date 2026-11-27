from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, Uuid, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class TaskModel(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint("state IN ('queued', 'running', 'done', 'dead')", name="state"),
        Index("ix_tasks_due", "run_at", postgresql_where=text("state = 'queued'")),
        Index(
            "ix_tasks_queued_by_workspace",
            "kind",
            "workspace_id",
            "run_at",
            postgresql_where=text("state = 'queued'"),
        ),
        Index("ix_tasks_leases", "lease_until", postgresql_where=text("state = 'running'")),
        Index(
            "uq_tasks_dedupe",
            "kind",
            "dedupe_key",
            unique=True,
            postgresql_where=text("state = 'queued' AND dedupe_key IS NOT NULL"),
        ),
        Index(
            "ix_tasks_finished",
            "finished_at",
            postgresql_where=text("state IN ('done', 'dead')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    dedupe_key: Mapped[str | None] = mapped_column(String(200))
    workspace_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    last_error: Mapped[str | None] = mapped_column(String(2000))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
