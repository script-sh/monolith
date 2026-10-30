from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from src.app.domain.playbooks.projections import Overview
    from src.app.domain.playbooks.repositories.overview_repository import OverviewRepository
    from src.app.domain.users.value_objects.user_id import UserId

TOP: Final = 5


class GetOverview:
    """Scoped by owner in the query, like every listing: there is no deny branch to route
    through the policy."""

    def __init__(self, overview: OverviewRepository) -> None:
        self._overview = overview

    async def execute(self, actor: UserId) -> Overview:
        return await self._overview.for_owner(actor, top=TOP)
