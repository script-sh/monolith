from __future__ import annotations

from typing import TYPE_CHECKING, Final

from sqlalchemy import text

from src.app.domain.playbooks.repositories.playbook_stats_repository import (
    RUN_STATUSES,
    DayStats,
    PeriodTotals,
    PlaybookStatsRepository,
)

if TYPE_CHECKING:
    from datetime import date, datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId

_PULLS_PER_DAY: Final = text(
    """
    SELECT (pulled_at AT TIME ZONE :zone)::date AS day,
           count(*) AS fetches,
           count(DISTINCT identity_key) AS identities
    FROM pull_events
    WHERE playbook_id = :playbook AND pulled_at >= :start AND pulled_at < :end
    GROUP BY 1
    """
)

_RUNS_PER_DAY: Final = text(
    """
    SELECT (r.reported_at AT TIME ZONE :zone)::date AS day,
           count(*) FILTER (WHERE r.status = 'ok') AS ok,
           count(*) FILTER (WHERE r.status = 'clean') AS clean,
           count(*) FILTER (WHERE r.status = 'drift') AS drift,
           count(*) FILTER (WHERE r.status = 'failed') AS failed,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY r.seconds) AS median,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY r.seconds) AS p95
    FROM version_runs r
    JOIN playbook_versions v ON v.id = r.version_id
    WHERE v.playbook_id = :playbook AND r.reported_at >= :start AND r.reported_at < :end
    GROUP BY 1
    """
)

_PULL_TOTALS: Final = text(
    """
    SELECT count(*), count(DISTINCT identity_key)
    FROM pull_events
    WHERE playbook_id = :playbook AND pulled_at >= :start AND pulled_at < :end
    """
)

_RUN_TOTALS: Final = text(
    """
    SELECT count(*), count(*) FILTER (WHERE r.status IN ('ok', 'clean'))
    FROM version_runs r
    JOIN playbook_versions v ON v.id = r.version_id
    WHERE v.playbook_id = :playbook AND r.reported_at >= :start AND r.reported_at < :end
    """
)


class SqlAlchemyPlaybookStatsRepository(PlaybookStatsRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def daily(
        self, playbook_id: PlaybookId, start: datetime, end: datetime, zone: str
    ) -> list[DayStats]:
        values = {"playbook": playbook_id.value, "start": start, "end": end, "zone": zone}
        pulls = {
            row.day: (int(row.fetches), int(row.identities))
            for row in await self._session.execute(_PULLS_PER_DAY, values)
        }
        runs = {row.day: row for row in await self._session.execute(_RUNS_PER_DAY, values)}
        days: set[date] = set(pulls) | set(runs)
        found = []
        for day in sorted(days):
            fetches, identities = pulls.get(day, (0, 0))
            run = runs.get(day)
            found.append(
                DayStats(
                    day=day,
                    fetches=fetches,
                    identities=identities,
                    runs={
                        status: 0 if run is None else int(getattr(run, status))
                        for status in RUN_STATUSES
                    },
                    seconds_median=None if run is None else float(run.median),
                    seconds_p95=None if run is None else float(run.p95),
                )
            )
        return found

    async def totals(self, playbook_id: PlaybookId, start: datetime, end: datetime) -> PeriodTotals:
        values = {"playbook": playbook_id.value, "start": start, "end": end}
        fetches, identities = (await self._session.execute(_PULL_TOTALS, values)).one()
        runs, finished = (await self._session.execute(_RUN_TOTALS, values)).one()
        return PeriodTotals(
            fetches=int(fetches), identities=int(identities), runs=int(runs), finished=int(finished)
        )
