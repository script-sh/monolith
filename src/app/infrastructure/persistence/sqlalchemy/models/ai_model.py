from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class AiProviderModel(Base):
    __tablename__ = "ai_providers"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('openrouter', 'openai', 'anthropic', 'openai_compatible')",
            name="kind_known",
        ),
        CheckConstraint("funding = 'byok'", name="funding_known"),
        CheckConstraint("status IN ('ok', 'unfunded', 'invalid', 'down')", name="status_known"),
        CheckConstraint(
            "(kind = 'openai_compatible') = (base_url IS NOT NULL)", name="base_url_for_compatible"
        ),
        UniqueConstraint("workspace_id", "name", name="uq_ai_providers_workspace_name"),
        UniqueConstraint("id", "workspace_id", name="uq_ai_providers_id_workspace"),
        Index("ix_ai_providers_workspace_id", "workspace_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    funding: Mapped[str] = mapped_column(String(10), nullable=False, server_default=text("'byok'"))
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(500))
    key_sealed: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    key_hint: Mapped[str] = mapped_column(String(4), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default=text("'ok'"))
    last_error: Mapped[str | None] = mapped_column(String(40))
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AiAssignmentModel(Base):
    __tablename__ = "ai_assignments"
    __table_args__ = (
        CheckConstraint(
            "purpose IN ('generate', 'explain', 'analyze', 'agent')", name="purpose_known"
        ),
        CheckConstraint("length(model) > 0", name="model_present"),
        CheckConstraint("max_output_tokens BETWEEN 256 AND 32000", name="max_output_tokens_range"),
        CheckConstraint(
            "(input_usd_per_mtok IS NULL) = (output_usd_per_mtok IS NULL) "
            "AND input_usd_per_mtok >= 0 AND output_usd_per_mtok >= 0",
            name="prices_paired",
        ),
        ForeignKeyConstraint(
            ["provider_id", "workspace_id"],
            ["ai_providers.id", "ai_providers.workspace_id"],
            name="fk_ai_assignments_provider_id_ai_providers",
            ondelete="NO ACTION",
        ),
        Index("ix_ai_assignments_provider_id", "provider_id"),
    )

    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    purpose: Mapped[str] = mapped_column(String(10), primary_key=True)
    provider_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    max_output_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("4096")
    )
    input_usd_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    output_usd_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    updated_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
