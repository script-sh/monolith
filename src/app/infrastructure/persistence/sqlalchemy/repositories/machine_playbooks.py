from __future__ import annotations

from typing import TYPE_CHECKING, Final

from sqlalchemy import text

from src.app.domain.fleet.machine import MACHINE_PLAYBOOKS_LIMIT, MachinePlaybook, MachinePlaybooks

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.workspaces.value_objects import WorkspaceId

_QUERY: Final = text(
    "WITH events AS ("
    " SELECT CAST(substr(e.identity_key, 6) AS uuid) AS machine_id, e.playbook_id, e.version_id,"
    " e.pulled_at AS at, 'pull' AS via FROM pull_events e"
    " WHERE e.identity_key = ANY(:keys) AND e.pulled_at > :since"
    " UNION ALL"
    " SELECT j.machine_id, j.playbook_id, j.version_id, j.finished_at, 'apply' FROM jobs j"
    " WHERE j.machine_id = ANY(:ids) AND j.kind = 'apply' AND j.state = 'finished'"
    " AND j.created_at > :since AND j.finished_at > :since"
    "), latest AS ("
    " SELECT DISTINCT ON (machine_id, playbook_id) machine_id, playbook_id, version_id, at, via"
    " FROM events ORDER BY machine_id, playbook_id, at DESC"
    "), named AS ("
    " SELECT l.machine_id, l.playbook_id, p.title, l.version_id, v.version_number,"
    " p.current_version_id IS NOT DISTINCT FROM l.version_id AS current, l.at, l.via,"
    " row_number() OVER (PARTITION BY l.machine_id ORDER BY l.at DESC, l.playbook_id) AS rank"
    " FROM latest l JOIN playbooks p ON p.id = l.playbook_id"
    " AND p.workspace_id = :workspace AND p.deleted_at IS NULL"
    " AND (CAST(:playbooks AS uuid[]) IS NULL OR p.id = ANY(CAST(:playbooks AS uuid[])))"
    " JOIN playbook_versions v ON v.id = l.version_id"
    ") SELECT * FROM named WHERE rank <= :limit ORDER BY machine_id, at DESC, playbook_id"
)


class SqlAlchemyMachinePlaybooks(MachinePlaybooks):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def of(
        self,
        workspace_id: WorkspaceId,
        machine_ids: Sequence[uuid.UUID],
        since: datetime,
        playbook_ids: frozenset[uuid.UUID] | None = None,
    ) -> dict[uuid.UUID, tuple[MachinePlaybook, ...]]:
        if not machine_ids:
            return {}
        rows = (
            await self._session.execute(
                _QUERY,
                {
                    "keys": [f"host:{machine_id}" for machine_id in machine_ids],
                    "ids": list(machine_ids),
                    "since": since,
                    "workspace": workspace_id.value,
                    "limit": MACHINE_PLAYBOOKS_LIMIT,
                    "playbooks": None if playbook_ids is None else list(playbook_ids),
                },
            )
        ).mappings()
        found: dict[uuid.UUID, list[MachinePlaybook]] = {}
        for row in rows:
            found.setdefault(row["machine_id"], []).append(
                MachinePlaybook(
                    playbook_id=row["playbook_id"],
                    title=row["title"],
                    version_id=row["version_id"],
                    version_number=row["version_number"],
                    current=bool(row["current"]),
                    last_at=row["at"],
                    via=row["via"],
                )
            )
        return {machine_id: tuple(items) for machine_id, items in found.items()}
