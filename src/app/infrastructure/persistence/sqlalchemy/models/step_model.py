from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class ModuleModel(Base):
    """A four-row lookup table, seeded by the migration. An integration test asserts the rows
    equal the ModuleName enum, so adding a member without a migration fails in CI rather than
    as a foreign-key violation at runtime."""

    __tablename__ = "modules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)


class StepModel(Base):
    """The CAS. Rows are global, immutable and shared across playbooks and users, so there is
    no owner column, no updated_at, and nothing ever writes to a row twice."""

    __tablename__ = "steps"

    hash_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # The pure action only. Never cwd, env or secrets: context lives on the assembly rows,
    # because baking it in here would fragment deduplication.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    module_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("modules.id"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
