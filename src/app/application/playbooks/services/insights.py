"""Tags and pull counts, looked up for whatever a response is about to show.

One service rather than a join in every query that builds a summary: summaries are assembled
on reads and on writes alike, and each place that answered with a summary would otherwise have
its own chance to forget a field. Each method is one query per kind of fact, never one per row.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.playbooks.dto.playbook_dto import PlaybookInsightDTO, PullsDTO

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.domain.playbooks.projections import PullStats
    from src.app.domain.playbooks.repositories.pull_stats_repository import PullStatsRepository
    from src.app.domain.playbooks.repositories.tag_repository import TagRepository
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId


def _pulls(stats: PullStats | None) -> PullsDTO:
    if stats is None:
        return PullsDTO.never()
    return PullsDTO(count=stats.count, last_pulled_at=stats.last_pulled_at)


class PlaybookInsights:
    def __init__(self, tags: TagRepository, pulls: PullStatsRepository) -> None:
        self._tags = tags
        self._pulls = pulls

    async def for_playbooks(
        self, ids: Sequence[PlaybookId]
    ) -> dict[PlaybookId, PlaybookInsightDTO]:
        if not ids:
            return {}
        tags = await self._tags.for_playbooks(ids)
        pulls = await self._pulls.for_playbooks(ids)
        return {
            playbook_id: PlaybookInsightDTO(
                tags=tags.get(playbook_id, ()), pulls=_pulls(pulls.get(playbook_id))
            )
            for playbook_id in ids
        }

    async def for_playbook(self, playbook_id: PlaybookId) -> PlaybookInsightDTO:
        return (await self.for_playbooks([playbook_id]))[playbook_id]

    async def for_versions(self, ids: Sequence[VersionId]) -> dict[VersionId, PullsDTO]:
        if not ids:
            return {}
        pulls = await self._pulls.for_versions(ids)
        return {version_id: _pulls(pulls.get(version_id)) for version_id in ids}

    async def for_version(self, version_id: VersionId) -> PullsDTO:
        return (await self.for_versions([version_id]))[version_id]
