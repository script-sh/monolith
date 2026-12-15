"""What a machine reports about its load (`MACHINE_INSIGHT_PLAN` 3.2): bounded, never trusted."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    import uuid
    from datetime import date, datetime

_Short = Annotated[str, Field(max_length=200)]
_Percent = Annotated[float, Field(ge=0, le=100)]
_Rate = Annotated[float, Field(ge=0, le=1e12)]
_Megabytes = Annotated[int, Field(ge=0, le=1_000_000_000)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DiskUse(_Strict):
    mount: _Short
    used_percent: _Percent
    inodes_used_percent: _Percent | None = None


class MetricsSample(_Strict):
    interval_seconds: Annotated[int, Field(ge=0, le=600)] = 0
    samples: Annotated[int, Field(ge=1, le=1000)]
    cpu_percent_avg: _Percent | None = None
    cpu_percent_max: _Percent | None = None
    cpu_per_core: Annotated[list[_Percent], Field(max_length=256)] = []
    load1: Annotated[float, Field(ge=0, le=100_000)] = 0
    load5: Annotated[float, Field(ge=0, le=100_000)] = 0
    load15: Annotated[float, Field(ge=0, le=100_000)] = 0
    memory_used_mb: _Megabytes = 0
    memory_used_max_mb: _Megabytes = 0
    memory_cached_mb: _Megabytes = 0
    memory_total_mb: _Megabytes = 0
    swap_used_mb: _Megabytes = 0
    disk_read_bps: _Rate | None = None
    disk_write_bps: _Rate | None = None
    net_rx_bps: _Rate | None = None
    net_tx_bps: _Rate | None = None
    processes: Annotated[int, Field(ge=0, le=10_000_000)] = 0
    threads: Annotated[int, Field(ge=0, le=100_000_000)] = 0
    disks: Annotated[list[DiskUse], Field(max_length=20)] = []

    @property
    def disk_max_used_percent(self) -> float | None:
        return max((disk.used_percent for disk in self.disks), default=None)


Range = Literal["1h", "6h", "24h", "7d", "30d"]
FieldGroup = Literal["cpu", "memory", "disk_io", "net", "load", "disks"]
Metric = Literal["cpu", "memory", "net", "disk_io"]

ROLLUP_BUCKET_SECONDS: Final = 300
LIVE_INTERVAL_SECONDS: Final = 2
SPARKLINE_POINTS: Final = 48
SPARKLINE_STEP_SECONDS: Final = 1800
MAX_SPARKLINE_MACHINES: Final = 100


@dataclass(frozen=True, slots=True)
class RangeSpec:
    span: timedelta
    step_seconds: int
    rollup: bool
    raw: bool = False


RANGES: Final[dict[str, RangeSpec]] = {
    "1h": RangeSpec(timedelta(hours=1), 30, rollup=False, raw=True),
    "6h": RangeSpec(timedelta(hours=6), 60, rollup=False),
    "24h": RangeSpec(timedelta(hours=24), 120, rollup=False),
    "7d": RangeSpec(timedelta(days=7), 900, rollup=True),
    "30d": RangeSpec(timedelta(days=30), 3600, rollup=True),
}

GROUP_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    "cpu": ("cpu_avg", "cpu_max"),
    "memory": ("mem_used_mb", "mem_used_max_mb", "mem_cached_mb", "mem_total_mb", "swap_used_mb"),
    "disk_io": ("disk_read_bps", "disk_write_bps"),
    "net": ("net_rx_bps", "net_tx_bps"),
    "load": ("load1", "load5", "load15"),
}


@dataclass(frozen=True, slots=True)
class SeriesPoint:
    at: datetime
    values: dict[str, float | None] | None


@dataclass(frozen=True, slots=True)
class DiskSeries:
    mount: str
    points: list[SeriesPoint]


@dataclass(frozen=True, slots=True)
class Series:
    range: str
    step_seconds: int
    points: list[SeriesPoint]
    disks: list[DiskSeries]


@dataclass(frozen=True, slots=True)
class MetricSummary:
    avg: float | None
    p95: float | None
    max: float | None


class MetricsStore(ABC):
    @abstractmethod
    async def record(
        self,
        machine_id: uuid.UUID,
        workspace_id: uuid.UUID,
        sample: MetricsSample,
        at: datetime,
    ) -> None:
        """Written in a savepoint: any error drops the sample, never the heartbeat."""

    @abstractmethod
    async def rollup(self, now: datetime) -> int: ...

    @abstractmethod
    async def maintain(self, rollup_days: int) -> None: ...

    @abstractmethod
    async def series(
        self,
        machine_id: uuid.UUID,
        spec: RangeSpec,
        groups: frozenset[str],
        now: datetime,
    ) -> tuple[list[tuple[datetime, dict[str, Any]]], dict[str, list[tuple[datetime, float]]]]: ...

    @abstractmethod
    async def summary(
        self, machine_id: uuid.UUID, spec: RangeSpec, now: datetime
    ) -> dict[str, MetricSummary]: ...

    @abstractmethod
    async def window(
        self, machine_id: uuid.UUID, start: datetime, end: datetime
    ) -> tuple[int, dict[str, MetricSummary]]:
        """Rolled-up buckets in [start, end): how many there are and their summary."""

    @abstractmethod
    async def disk_hourly(
        self, machine_id: uuid.UUID, since: datetime
    ) -> dict[str, list[tuple[datetime, float]]]:
        """Per mount, the hourly maximum of used percent (rolled-up buckets), oldest first."""

    @abstractmethod
    async def buckets_per_day(self, machine_id: uuid.UUID, since: datetime) -> dict[date, int]:
        """Distinct five-minute buckets with a sample, per UTC day, rolled up or still raw."""

    @abstractmethod
    async def trend(
        self, machine_id: uuid.UUID, start: datetime, end: datetime
    ) -> list[tuple[datetime, float | None, float | None]]:
        """Rolled-up buckets in [start, end), oldest first: CPU and memory percent."""

    @abstractmethod
    async def sparklines(
        self, machine_ids: list[uuid.UUID], metric: str, now: datetime
    ) -> dict[uuid.UUID, list[float | None]]: ...
