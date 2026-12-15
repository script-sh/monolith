"""When a disk will be full (`MACHINE_INSIGHT_PLAN` 13).

A least-squares line through the hourly maximum of a mount's used percent over the last week.
It is believed only when the line explains the data (R² of 0.8) and rises by a real amount: a flat
or noisy disk gets no date, because a made-up date is worse than none.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal

MIN_HOURS: Final = 48
MIN_R_SQUARED: Final = 0.8
MIN_SLOPE_PER_DAY: Final = 0.1
HORIZON_DAYS: Final = 365
FULL: Final = 100.0

Outlook = Literal["filling", "steady", "unclear", "not_enough_data"]


@dataclass(frozen=True, slots=True)
class DiskForecast:
    outlook: Outlook
    used_percent: float | None
    slope_per_day: float | None
    r_squared: float | None
    days_until_full: float | None
    full_at: datetime | None


def forecast(hourly: list[tuple[datetime, float]], now: datetime) -> DiskForecast:
    if len(hourly) < MIN_HOURS:
        latest = hourly[-1][1] if hourly else None
        return DiskForecast("not_enough_data", latest, None, None, None, None)
    origin = hourly[0][0]
    xs = [(at - origin).total_seconds() / 86400 for at, _ in hourly]
    ys = [used for _, used in hourly]
    n = len(xs)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    spread_x = sum((x - mean_x) ** 2 for x in xs)
    spread_y = sum((y - mean_y) ** 2 for y in ys)
    covariance = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
    slope = covariance / spread_x if spread_x else 0.0
    intercept = mean_y - slope * mean_x
    r_squared = (covariance**2) / (spread_x * spread_y) if spread_x and spread_y else 0.0
    current = ys[-1]
    if slope < MIN_SLOPE_PER_DAY:
        return DiskForecast("steady", current, round(slope, 3), round(r_squared, 3), None, None)
    if r_squared < MIN_R_SQUARED:
        return DiskForecast("unclear", current, round(slope, 3), round(r_squared, 3), None, None)
    fitted_now = intercept + slope * xs[-1]
    days = max(0.0, (FULL - fitted_now) / slope)
    if days > HORIZON_DAYS:
        return DiskForecast("steady", current, round(slope, 3), round(r_squared, 3), None, None)
    return DiskForecast(
        "filling",
        current,
        round(slope, 3),
        round(r_squared, 3),
        round(days, 1),
        now + timedelta(days=days),
    )
