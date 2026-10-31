from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from src.app.infrastructure.persistence.sqlalchemy.database import Base


class CatalogListingModel(Base):
    """`CATALOG_SPEC.md` L1. Presence is the listing; `listed_by` is kept for the record and goes
    NULL with the account rather than taking the listing with it."""

    __tablename__ = "catalog_listings"

    playbook_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("playbooks.id", ondelete="CASCADE"), primary_key=True
    )
    listed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    listed_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
