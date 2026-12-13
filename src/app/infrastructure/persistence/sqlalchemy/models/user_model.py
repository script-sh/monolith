from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class UserModel(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "onboarding_intent IN ('solo', 'team', 'company')", name="onboarding_intent"
        ),
        # Partial: the purge sweep only ever looks for deactivated rows.
        Index(
            "ix_users_deleted_at",
            "deleted_at",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(70), nullable=False, unique=True)
    # Nullable for accounts that will arrive through OAuth or email OTP.
    username: Mapped[str | None] = mapped_column(String(50), unique=True)
    password_hash: Mapped[str | None] = mapped_column(Text)
    # Stays NULL for password signups, which prove nothing about the address.
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    username_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Unique so two handles cannot look alike to a reader who is not checking closely.
    confusable_skeleton: Mapped[str | None] = mapped_column(String(50), unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    onboarding_intent: Mapped[str | None] = mapped_column(String(10))
