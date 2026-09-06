from datetime import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class RetiredUsernameModel(Base):
    """Holds a handle after its user row is gone, so a departed identity is never reissued."""

    __tablename__ = "retired_usernames"

    username: Mapped[str] = mapped_column(String(50), primary_key=True)
    confusable_skeleton: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    retired_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
