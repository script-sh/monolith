"""Did a change hurt a machine? (`MACHINE_INSIGHT_PLAN` 8.1)

The verdict is arithmetic over two windows of rolled-up metrics, never a model's opinion: a model is
told the verdict and the evidence and may not upgrade a `no_clear_change` into a cause.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.app.domain.fleet.metrics import MetricSummary

MIN_BUCKETS: Final = 12
RATIO: Final = 1.5
SUSTAINED: Final = 1.25
FLOORS: Final = {"cpu": 10.0, "memory": 10.0, "load1": 1.0}

Verdict = Literal["regressed", "no_clear_change", "insufficient_data"]


@dataclass(frozen=True, slots=True)
class WindowStats:
    buckets: int
    metrics: Mapping[str, MetricSummary]


@dataclass(frozen=True, slots=True)
class Judgement:
    verdict: Verdict
    regressed: tuple[str, ...]


def judge(before: WindowStats, after: WindowStats) -> Judgement:
    if before.buckets < MIN_BUCKETS or after.buckets < MIN_BUCKETS:
        return Judgement("insufficient_data", ())
    regressed: list[str] = []
    for name, floor in FLOORS.items():
        was, now = before.metrics.get(name), after.metrics.get(name)
        if was is None or now is None:
            continue
        if None in (was.p95, now.p95, was.avg, now.avg):
            continue
        assert was.p95 is not None
        assert now.p95 is not None
        assert was.avg is not None
        assert now.avg is not None
        if (
            now.p95 > was.p95 * RATIO
            and now.p95 - was.p95 > floor
            and now.avg > was.avg * SUSTAINED
        ):
            regressed.append(name)
    return Judgement("regressed" if regressed else "no_clear_change", tuple(regressed))
