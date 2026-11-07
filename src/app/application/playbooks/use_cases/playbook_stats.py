"""Fetches and runs of one playbook per day (`PLAYBOOK_STATS_SPEC.md`)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING, Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.core.errors.base import ValidationError
from src.app.domain.playbooks.errors.playbook_errors import PlaybookNotFoundError
from src.app.domain.playbooks.repositories.playbook_stats_repository import DayStats

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.repositories.playbook_stats_repository import (
        PeriodTotals,
        PlaybookStatsRepository,
    )
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId

MAX_DAYS: Final = 90


class UnknownTimeZoneError(ValidationError):
    pass


@dataclass(frozen=True, slots=True)
class PlaybookStats:
    days: list[DayStats]
    current: PeriodTotals
    previous: PeriodTotals


class GetPlaybookStats:
    def __init__(self, playbooks: PlaybookRepository, stats: PlaybookStatsRepository) -> None:
        self._playbooks = playbooks
        self._stats = stats

    async def execute(
        self,
        actor: Principal,
        playbook_id: PlaybookId,
        *,
        days: int,
        zone: str,
        now: datetime | None = None,
    ) -> PlaybookStats:
        local = time_zone(zone)
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.VIEW)
        return await stats_of(self._stats, playbook_id, days, zone, local, now)


def time_zone(zone: str) -> ZoneInfo:
    try:
        return ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError) as unknown:
        raise UnknownTimeZoneError(f"Unknown time zone: {zone}") from unknown


async def stats_of(
    stats: PlaybookStatsRepository,
    playbook_id: PlaybookId,
    days: int,
    zone: str,
    local: ZoneInfo,
    now: datetime | None = None,
) -> PlaybookStats:
    moment = now or datetime.now(UTC)
    first = moment.astimezone(local).date() - timedelta(days=days - 1)
    start = datetime.combine(first, time(), tzinfo=local)
    previous_start = datetime.combine(first - timedelta(days=days), time(), tzinfo=local)
    found = {entry.day: entry for entry in await stats.daily(playbook_id, start, moment, zone)}
    window = [first + timedelta(days=offset) for offset in range(days)]
    return PlaybookStats(
        days=[found.get(day, DayStats(day=day)) for day in window],
        current=await stats.totals(playbook_id, start, moment),
        previous=await stats.totals(playbook_id, previous_start, start),
    )
