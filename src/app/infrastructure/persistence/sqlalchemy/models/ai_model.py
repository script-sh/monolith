from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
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
    func,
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
        CheckConstraint("num_nonnulls(workspace_id, organization_id) = 1", name="one_owner"),
        UniqueConstraint("workspace_id", "name", name="uq_ai_providers_workspace_name"),
        UniqueConstraint("organization_id", "name", name="uq_ai_providers_organization_name"),
        Index("ix_ai_providers_workspace_id", "workspace_id"),
        Index("ix_ai_providers_organization_id", "organization_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    organization_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE")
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
    catalog_refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    catalog_outcome: Mapped[str | None] = mapped_column(String(24))
    catalog_complete: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )


class AiAssignmentModel(Base):
    __tablename__ = "ai_assignments"
    __table_args__ = (
        CheckConstraint(
            "purpose IN ('generate', 'explain', 'analyze', 'agent', 'transcribe')",
            name="purpose_known",
        ),
        CheckConstraint("usd_per_minute >= 0", name="usd_per_minute_nonnegative"),
        CheckConstraint(
            "purpose = 'transcribe' OR usd_per_minute IS NULL",
            name="usd_per_minute_transcribe_only",
        ),
        CheckConstraint(
            "purpose <> 'transcribe' OR "
            "(input_usd_per_mtok IS NULL AND output_usd_per_mtok IS NULL)",
            name="transcribe_priced_per_minute",
        ),
        CheckConstraint("length(model) > 0", name="model_present"),
        CheckConstraint("max_output_tokens BETWEEN 256 AND 32000", name="max_output_tokens_range"),
        CheckConstraint(
            "(input_usd_per_mtok IS NULL) = (output_usd_per_mtok IS NULL) "
            "AND input_usd_per_mtok >= 0 AND output_usd_per_mtok >= 0",
            name="prices_paired",
        ),
        ForeignKeyConstraint(
            ["provider_id"],
            ["ai_providers.id"],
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
    usd_per_minute: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    updated_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AiBudgetModel(Base):
    __tablename__ = "ai_budgets"
    __table_args__ = (
        CheckConstraint(
            "monthly_usd IS NOT NULL OR daily_usd IS NOT NULL", name="one_period_present"
        ),
        CheckConstraint("monthly_usd > 0", name="monthly_positive"),
        CheckConstraint("daily_usd > 0", name="daily_positive"),
    )

    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    monthly_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    daily_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    updated_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AiReservationModel(Base):
    __tablename__ = "ai_reservations"
    __table_args__ = (Index("ix_ai_reservations_workspace_expires", "workspace_id", "expires_at"),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    amount_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    purpose: Mapped[str] = mapped_column(String(10), nullable=False)
    provider_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    provider_kind: Mapped[str | None] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    user_id: Mapped[int | None] = mapped_column(BigInteger)
    operator_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))


class AiUsageModel(Base):
    __tablename__ = "ai_usage"
    __table_args__ = (
        CheckConstraint(
            "purpose IN ('generate', 'explain', 'analyze', 'agent', 'test', 'transcribe')",
            name="purpose_known",
        ),
        CheckConstraint("audio_ms >= 0", name="audio_ms_nonnegative"),
        CheckConstraint("source IN ('workspace', 'platform')", name="source_known"),
        CheckConstraint("num_nonnulls(workspace_id, organization_id) >= 1", name="owner"),
        Index("ix_ai_usage_workspace_at", "workspace_id", "at"),
        {"postgresql_partition_by": "RANGE (at)"},
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True, server_default=func.now()
    )
    workspace_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    organization_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    purpose: Mapped[str] = mapped_column(String(10), nullable=False)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    provider_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    provider_kind: Mapped[str | None] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    user_id: Mapped[int | None] = mapped_column(BigInteger)
    operator_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    session_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    agent: Mapped[str | None] = mapped_column(String(20))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    audio_ms: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    input_usd_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    output_usd_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    cost_estimated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)


class AiModelCatalogModel(Base):
    __tablename__ = "ai_model_catalog"
    __table_args__ = (
        CheckConstraint("price_source IN ('provider', 'table')", name="price_source_known"),
        CheckConstraint("effort_style IN ('reasoning', 'effort')", name="effort_style_known"),
        CheckConstraint(
            "(input_usd_per_mtok IS NULL) = (output_usd_per_mtok IS NULL)", name="prices_paired"
        ),
    )

    provider_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("ai_providers.id", ondelete="CASCADE"),
        primary_key=True,
    )
    model: Mapped[str] = mapped_column(String(200), primary_key=True)
    name: Mapped[str | None] = mapped_column(String(200))
    context_window: Mapped[int | None] = mapped_column(Integer)
    max_output_tokens: Mapped[int | None] = mapped_column(Integer)
    input_usd_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    output_usd_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    price_source: Mapped[str | None] = mapped_column(String(8))
    price_table_version: Mapped[str | None] = mapped_column(String(16))
    tool_calling: Mapped[bool | None] = mapped_column(Boolean)
    effort: Mapped[bool | None] = mapped_column(Boolean)
    effort_style: Mapped[str | None] = mapped_column(String(10))
    forced_tools: Mapped[bool | None] = mapped_column(Boolean)
    image_input: Mapped[bool | None] = mapped_column(Boolean)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AiChatModelModel(Base):
    __tablename__ = "ai_chat_models"
    __table_args__ = (
        ForeignKeyConstraint(
            ["provider_id"], ["ai_providers.id"], name="fk_ai_chat_models_provider_id_ai_providers"
        ),
        CheckConstraint("(provider_id IS NULL) = (model IS NULL)", name="platform_has_no_model"),
        CheckConstraint(
            "(input_usd_per_mtok IS NULL) = (output_usd_per_mtok IS NULL)", name="prices_paired"
        ),
        CheckConstraint(
            "input_usd_per_mtok IS NULL OR (input_usd_per_mtok >= 0 AND output_usd_per_mtok >= 0)",
            name="prices_nonnegative",
        ),
        CheckConstraint("max_output_tokens BETWEEN 256 AND 32000", name="max_output_tokens_range"),
        CheckConstraint(
            "provider_id IS NOT NULL OR (input_usd_per_mtok IS NULL "
            "AND NOT tool_calling_confirmed AND NOT effort_confirmed)",
            name="platform_plain",
        ),
        Index(
            "uq_ai_chat_models_entry",
            "workspace_id",
            "provider_id",
            "model",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index(
            "uq_ai_chat_models_default",
            "workspace_id",
            unique=True,
            postgresql_where=text("is_default"),
        ),
        Index("ix_ai_chat_models_provider", "provider_id", "model"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    provider_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    model: Mapped[str | None] = mapped_column(String(200))
    label: Mapped[str | None] = mapped_column(String(80))
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    max_output_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("4096")
    )
    input_usd_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    output_usd_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    tool_calling_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    effort_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    context_window: Mapped[int | None] = mapped_column(Integer)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
