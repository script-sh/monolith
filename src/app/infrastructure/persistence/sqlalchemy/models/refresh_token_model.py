from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, Uuid, func, text
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class RefreshTokenModel(Base):
    __tablename__ = "refresh_tokens"

    jti: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    # CASCADE is load-bearing, not tidiness: the purge job hard-deletes users, and the
    # default NO ACTION makes that fail outright for anyone who ever logged in.
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[str | None] = mapped_column(String(10))
    # Truncated on the way in: a UA header is attacker-controlled and unbounded.
    user_agent: Mapped[str | None] = mapped_column(String(400))
    created_ip: Mapped[str | None] = mapped_column(INET)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        # Partial index: revoke-all only ever touches a user's unrevoked tokens.
        Index(
            "ix_refresh_tokens_user_id_unrevoked",
            "user_id",
            postgresql_where=text("revoked_at IS NULL"),
        ),
        # Drives the prune sweep, which scans by age.
        Index("ix_refresh_tokens_expires_at", "expires_at"),
    )
