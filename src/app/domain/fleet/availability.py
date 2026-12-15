"""How much of each day a machine was reporting (`MACHINE_INSIGHT_PLAN` 13).

A five-minute bucket with a sample in it is a bucket the machine was up for. Only the span a machine
could have reported in counts: never before it enrolled, never after now.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Final

BUCKET_SECONDS: Final = 300
MAX_DAYS: Final = 30


@dataclass(frozen=True, slots=True)
class DayAvailability:
    day: date
    up_percent: float | None


@dataclass(frozen=True, slots=True)
class Availability:
    days: list[DayAvailability]
    overall_percent: float | None


def _expected(day: date, enrolled_at: datetime, now: datetime) -> float:
    start = max(datetime.combine(day, time.min, UTC), enrolled_at)
    end = min(datetime.combine(day, time.min, UTC) + timedelta(days=1), now)
    return max(0.0, (end - start).total_seconds() / BUCKET_SECONDS)


def availability(
    counts: dict[date, int], enrolled_at: datetime, now: datetime, days: int
) -> Availability:
    today = now.astimezone(UTC).date()
    shown: list[DayAvailability] = []
    covered = 0.0
    possible = 0.0
    for offset in range(days - 1, -1, -1):
        day = today - timedelta(days=offset)
        expected = _expected(day, enrolled_at, now)
        if expected < 1:
            shown.append(DayAvailability(day, None))
            continue
        up = min(float(counts.get(day, 0)), expected)
        covered += up
        possible += expected
        shown.append(DayAvailability(day, round(up / expected * 100, 1)))
    overall = round(covered / possible * 100, 1) if possible else None
    return Availability(shown, overall)
