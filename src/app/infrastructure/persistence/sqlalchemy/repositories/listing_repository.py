from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from src.app.domain.catalog.listing import ListingRepository
from src.app.infrastructure.persistence.sqlalchemy.models.catalog_model import CatalogListingModel

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.users.value_objects.user_id import UserId


class SqlAlchemyListingRepository(ListingRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def listed_at(self, playbook_id: PlaybookId) -> datetime | None:
        found: datetime | None = await self._session.scalar(
            select(CatalogListingModel.listed_at).where(
                CatalogListingModel.playbook_id == playbook_id.value
            )
        )
        return found

    async def list(self, playbook_id: PlaybookId, by: UserId, at: datetime) -> datetime:
        await self._session.execute(
            insert(CatalogListingModel)
            .values(playbook_id=playbook_id.value, listed_at=at, listed_by=by.value)
            .on_conflict_do_nothing(index_elements=[CatalogListingModel.playbook_id])
        )
        listed_at = await self.listed_at(playbook_id)
        assert listed_at is not None
        return listed_at

    async def unlist(self, playbook_id: PlaybookId) -> None:
        await self._session.execute(
            delete(CatalogListingModel).where(CatalogListingModel.playbook_id == playbook_id.value)
        )
