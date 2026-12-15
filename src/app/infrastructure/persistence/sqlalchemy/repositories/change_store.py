from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import text

from src.app.domain.fleet.changes import ChangeStore, DayCount, JobWindow, StoredChange

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from datetime import date, datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.fleet.changes import Attributed

_WINDOWS: Final = text(
    "SELECT j.id, j.version_id, j.started_at, j.finished_at, "
    "COALESCE(a.decided_by, j.requested_by_user_id), "
    "COALESCE((SELECT array_agg(DISTINCT n) FROM playbook_version_steps vs "
    "JOIN steps s ON s.hash_id = vs.step_id, LATERAL unnest(ARRAY["
    "s.payload ->> 'name', s.payload -> 'names' ->> 'apt', s.payload -> 'names' ->> 'apk']) AS n "
    "WHERE vs.version_id = j.version_id AND s.payload ->> 'module' = 'package' "
    "AND n IS NOT NULL), ARRAY[]::text[]) "
    "FROM jobs j LEFT JOIN version_approvals a ON a.version_id = j.version_id "
    "WHERE j.machine_id = :machine AND j.kind = 'apply' AND j.started_at IS NOT NULL "
    "AND j.started_at <= :at AND (j.finished_at IS NULL OR j.finished_at >= :since)"
)
_INSERT: Final = text(
    "INSERT INTO machine_changes (machine_id, workspace_id, at, since, inventory_hash, kind, "
    "subject, before, after, attribution, job_id, version_id, approved_by, severity) VALUES "
    "(:machine, :workspace, :at, :since, :hash, :kind, :subject, CAST(:before AS jsonb), "
    "CAST(:after AS jsonb), :attribution, :job, :version, :approved, :severity) "
    "ON CONFLICT (machine_id, inventory_hash, kind, subject) DO NOTHING"
)
_PRUNE: Final = text("DELETE FROM machine_changes WHERE machine_id = :machine AND at < :cutoff")
_COLUMNS: Final = (
    "id, machine_id, at, since, kind, subject, before, after, attribution, job_id, version_id, "
    "approved_by, severity"
)
_CALENDAR: Final = text(
    "SELECT (at AT TIME ZONE 'UTC')::date AS day, "
    "count(*) FILTER (WHERE attribution <> 'unmanaged'), "
    "count(*) FILTER (WHERE attribution = 'unmanaged') "
    "FROM machine_changes WHERE workspace_id = :workspace "
    "AND at >= CAST(:today AS date) - :days GROUP BY 1 ORDER BY 1"
)


def _feed(scope: str) -> Any:
    return text(
        f"SELECT {_COLUMNS} FROM machine_changes WHERE {scope} = :scope "
        "AND (CAST(:since AS timestamptz) IS NULL OR at >= :since) "
        "AND (cardinality(CAST(:kinds AS text[])) = 0 OR kind = ANY(CAST(:kinds AS text[]))) "
        "AND (CAST(:attribution AS text) IS NULL OR attribution = :attribution) "
        "AND (CAST(:before_id AS bigint) IS NULL OR id < :before_id) "
        "ORDER BY id DESC LIMIT :limit"
    )


_MACHINE_FEED: Final = _feed("machine_id")
_WORKSPACE_FEED: Final = _feed("workspace_id")


def _stored(row: Any) -> StoredChange:
    return StoredChange(*row)


class SqlAlchemyChangeStore(ChangeStore):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def job_windows(
        self, machine_id: uuid.UUID, since: datetime, at: datetime
    ) -> list[JobWindow]:
        result = await self._session.execute(
            _WINDOWS, {"machine": machine_id, "since": since, "at": at}
        )
        return [
            JobWindow(job, version, started, finished, approved, frozenset(names))
            for job, version, started, finished, approved, names in result.all()
        ]

    async def record(
        self,
        machine_id: uuid.UUID,
        workspace_id: uuid.UUID,
        inventory_hash: str,
        at: datetime,
        since: datetime | None,
        found: Sequence[Attributed],
    ) -> None:
        for item in found:
            await self._session.execute(
                _INSERT,
                {
                    "machine": machine_id,
                    "workspace": workspace_id,
                    "at": at,
                    "since": since,
                    "hash": inventory_hash,
                    "kind": item.change.kind,
                    "subject": item.change.subject[:300],
                    "before": json.dumps(item.change.before),
                    "after": json.dumps(item.change.after),
                    "attribution": item.attribution.value,
                    "job": item.job_id,
                    "version": item.version_id,
                    "approved": item.approved_by,
                    "severity": item.change.severity,
                },
            )

    async def prune(self, machine_id: uuid.UUID, cutoff: datetime) -> None:
        await self._session.execute(_PRUNE, {"machine": machine_id, "cutoff": cutoff})

    async def _page(
        self,
        query: Any,
        scope: uuid.UUID,
        since: datetime | None,
        kinds: Sequence[str],
        attribution: str | None,
        before_id: int | None,
        limit: int,
    ) -> list[StoredChange]:
        result = await self._session.execute(
            query,
            {
                "scope": scope,
                "since": since,
                "kinds": list(kinds),
                "attribution": attribution,
                "before_id": before_id,
                "limit": limit,
            },
        )
        return [_stored(row) for row in result.all()]

    async def of_machine(
        self,
        machine_id: uuid.UUID,
        *,
        since: datetime | None,
        kinds: Sequence[str],
        attribution: str | None,
        before_id: int | None,
        limit: int,
    ) -> list[StoredChange]:
        return await self._page(
            _MACHINE_FEED, machine_id, since, kinds, attribution, before_id, limit
        )

    async def of_workspace(
        self,
        workspace_id: uuid.UUID,
        *,
        since: datetime | None,
        kinds: Sequence[str],
        attribution: str | None,
        before_id: int | None,
        limit: int,
    ) -> list[StoredChange]:
        return await self._page(
            _WORKSPACE_FEED, workspace_id, since, kinds, attribution, before_id, limit
        )

    async def calendar(self, workspace_id: uuid.UUID, days: int, today: date) -> list[DayCount]:
        result = await self._session.execute(
            _CALENDAR, {"workspace": workspace_id, "today": today, "days": days}
        )
        return [DayCount(day, managed, unmanaged) for day, managed, unmanaged in result.all()]
