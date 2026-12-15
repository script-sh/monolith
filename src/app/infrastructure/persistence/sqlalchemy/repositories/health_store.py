from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

from sqlalchemy import text

from src.app.domain.fleet.health import DailyHealth, Health, HealthStore

if TYPE_CHECKING:
    import uuid
    from datetime import date

    from sqlalchemy.ext.asyncio import AsyncSession

_LAST_CHECKS: Final = text(
    "SELECT DISTINCT ON (machine_id) machine_id, outcome FROM jobs "
    "WHERE machine_id = ANY(:machines) AND kind = 'check' AND state = 'finished' "
    "ORDER BY machine_id, finished_at DESC"
)
_RECORD: Final = text(
    "INSERT INTO machine_health_daily (machine_id, workspace_id, day, score, categories) "
    "VALUES (:machine, :workspace, :day, :score, CAST(:categories AS jsonb)) "
    "ON CONFLICT (machine_id, day) DO UPDATE SET score = EXCLUDED.score, "
    "categories = EXCLUDED.categories"
)
_HISTORY: Final = text(
    "SELECT day, score, categories FROM machine_health_daily "
    "WHERE machine_id = :machine AND day > CAST(:today AS date) - :days ORDER BY day"
)
_FLEET: Final = text(
    "SELECT day, round(avg(score))::int, "
    "jsonb_build_object("
    "'security', round(avg((categories->>'security')::int))::int, "
    "'reliability', round(avg((categories->>'reliability')::int))::int, "
    "'performance', round(avg((categories->>'performance')::int))::int, "
    "'hygiene', round(avg((categories->>'hygiene')::int))::int, "
    "'compliance', round(avg((categories->>'compliance')::int))::int) "
    "FROM machine_health_daily "
    "WHERE workspace_id = :workspace AND day > CAST(:today AS date) - :days "
    "GROUP BY day ORDER BY day"
)


class SqlAlchemyHealthStore(HealthStore):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def last_checks(self, machine_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
        if not machine_ids:
            return {}
        result = await self._session.execute(_LAST_CHECKS, {"machines": machine_ids})
        return {row[0]: str(row[1]) for row in result.all()}

    async def record_day(
        self, machine_id: uuid.UUID, workspace_id: uuid.UUID, day: date, health: Health
    ) -> None:
        await self._session.execute(
            _RECORD,
            {
                "machine": machine_id,
                "workspace": workspace_id,
                "day": day,
                "score": health.score,
                "categories": json.dumps(health.categories),
            },
        )

    async def history(self, machine_id: uuid.UUID, days: int, today: date) -> list[DailyHealth]:
        result = await self._session.execute(
            _HISTORY, {"machine": machine_id, "today": today, "days": days}
        )
        return [
            DailyHealth(day, score, dict(categories)) for day, score, categories in result.all()
        ]

    async def fleet_history(
        self, workspace_id: uuid.UUID, days: int, today: date
    ) -> list[DailyHealth]:
        result = await self._session.execute(
            _FLEET, {"workspace": workspace_id, "today": today, "days": days}
        )
        return [
            DailyHealth(day, score, dict(categories)) for day, score, categories in result.all()
        ]
