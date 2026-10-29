from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import CIDR
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class IpRuleModel(Base):
    """`ON DELETE CASCADE` is load-bearing. The purge job hard-deletes a departing user's private
    playbooks with a plain DELETE, and without the cascade the first one carrying a rule would
    fail the whole purge on this foreign key.

    The unique constraint's leading column also serves the per-playbook lookup every pull makes,
    so no separate index is declared.
    """

    __tablename__ = "playbook_ip_rules"
    __table_args__ = (
        CheckConstraint("mode IN ('allow', 'deny')", name="mode_known"),
        UniqueConstraint("playbook_id", "mode", "cidr"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    playbook_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbooks.id", ondelete="CASCADE"), nullable=False
    )
    mode: Mapped[str] = mapped_column(String(5), nullable=False)
    cidr: Mapped[str] = mapped_column(CIDR, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
