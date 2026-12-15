from __future__ import annotations

import json
from collections import defaultdict
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import text

from src.app.core.logging.logger import get_logger
from src.app.domain.fleet.metrics import (
    GROUP_FIELDS,
    ROLLUP_BUCKET_SECONDS,
    SPARKLINE_POINTS,
    SPARKLINE_STEP_SECONDS,
    MetricsStore,
    MetricSummary,
)

if TYPE_CHECKING:
    import uuid
    from datetime import date, datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.fleet.metrics import MetricsSample, RangeSpec

logger = get_logger(__name__)

_INSERT: Final = text(
    "INSERT INTO machine_metrics (machine_id, workspace_id, at, interval_seconds, cpu_avg, "
    "cpu_max, load1, load5, load15, mem_used_mb, mem_used_max_mb, mem_cached_mb, mem_total_mb, "
    "swap_used_mb, "
    "disk_read_bps, disk_write_bps, net_rx_bps, net_tx_bps, processes, disks, cpu_per_core) "
    "VALUES (:machine, :workspace, :at, :interval, :cpu_avg, :cpu_max, :load1, :load5, :load15, "
    ":mem_used, :mem_used_max, :mem_cached, :mem_total, :swap, :disk_read, :disk_write, :net_rx, "
    ":net_tx, :processes, CAST(:disks AS jsonb), :cores)"
)

_SUMMARY: Final = text(
    "UPDATE machines SET metrics_at = :at, cpu_now = :cpu, mem_used_now_mb = :mem_used, "
    "mem_total_now_mb = :mem_total, disk_max_used_percent = :disk WHERE id = :machine"
)

_ROLLUP: Final = text(
    """
INSERT INTO machine_metrics_5m (
  machine_id, workspace_id, bucket, samples, cpu_avg, cpu_max, cpu_p95, load1_avg,
  mem_used_avg_mb, mem_used_max_mb, mem_total_mb, swap_used_max_mb,
  disk_read_bps_avg, disk_write_bps_avg, net_rx_bps_avg, net_tx_bps_avg, disks_max)
SELECT g.machine_id, g.workspace_id, g.bucket, g.samples, g.cpu_avg, g.cpu_max, g.cpu_p95,
  g.load1_avg, g.mem_used_avg_mb, g.mem_used_max_mb, g.mem_total_mb, g.swap_used_max_mb,
  g.disk_read_bps_avg, g.disk_write_bps_avg, g.net_rx_bps_avg, g.net_tx_bps_avg,
  coalesce((
    SELECT jsonb_object_agg(d.mount, d.used) FROM (
      SELECT e->>'mount' AS mount, max((e->>'used_percent')::real) AS used
      FROM machine_metrics r, jsonb_array_elements(r.disks) e
      WHERE r.machine_id = g.machine_id AND r.at >= g.bucket
        AND r.at < g.bucket + make_interval(secs => :bucket)
      GROUP BY 1
    ) d
  ), '{}'::jsonb)
FROM (
  SELECT machine_id, max(workspace_id::text)::uuid AS workspace_id,
    to_timestamp(floor(extract(epoch FROM at) / :bucket) * :bucket) AS bucket,
    count(*)::smallint AS samples,
    avg(cpu_avg)::real AS cpu_avg, max(cpu_max)::real AS cpu_max,
    percentile_cont(0.95) WITHIN GROUP (ORDER BY cpu_avg)::real AS cpu_p95,
    avg(load1)::real AS load1_avg,
    round(avg(mem_used_mb))::integer AS mem_used_avg_mb, max(mem_used_max_mb) AS mem_used_max_mb,
    max(mem_total_mb) AS mem_total_mb, max(swap_used_mb) AS swap_used_max_mb,
    avg(disk_read_bps) AS disk_read_bps_avg, avg(disk_write_bps) AS disk_write_bps_avg,
    avg(net_rx_bps) AS net_rx_bps_avg, avg(net_tx_bps) AS net_tx_bps_avg
  FROM machine_metrics
  WHERE at >= to_timestamp(floor(extract(epoch FROM CAST(:now AS timestamptz)) / :bucket) * :bucket)
        - make_interval(mins => 30)
    AND at < to_timestamp(floor(extract(epoch FROM CAST(:now AS timestamptz)) / :bucket) * :bucket)
  GROUP BY machine_id, 3
) g
ON CONFLICT (machine_id, bucket) DO UPDATE SET
  workspace_id = EXCLUDED.workspace_id, samples = EXCLUDED.samples, cpu_avg = EXCLUDED.cpu_avg,
  cpu_max = EXCLUDED.cpu_max, cpu_p95 = EXCLUDED.cpu_p95, load1_avg = EXCLUDED.load1_avg,
  mem_used_avg_mb = EXCLUDED.mem_used_avg_mb, mem_used_max_mb = EXCLUDED.mem_used_max_mb,
  mem_total_mb = EXCLUDED.mem_total_mb, swap_used_max_mb = EXCLUDED.swap_used_max_mb,
  disk_read_bps_avg = EXCLUDED.disk_read_bps_avg, disk_write_bps_avg = EXCLUDED.disk_write_bps_avg,
  net_rx_bps_avg = EXCLUDED.net_rx_bps_avg, net_tx_bps_avg = EXCLUDED.net_tx_bps_avg,
  disks_max = EXCLUDED.disks_max
"""
)

_RAW_COLUMNS: Final = {
    "cpu_avg": ("avg(cpu_avg)", "cpu_avg"),
    "cpu_max": ("max(cpu_max)", "cpu_max"),
    "mem_used_mb": ("avg(mem_used_mb)", "mem_used_mb"),
    "mem_used_max_mb": ("max(mem_used_max_mb)", "mem_used_max_mb"),
    "mem_cached_mb": ("avg(mem_cached_mb)", "mem_cached_mb"),
    "mem_total_mb": ("max(mem_total_mb)", "mem_total_mb"),
    "swap_used_mb": ("max(swap_used_mb)", "swap_used_mb"),
    "disk_read_bps": ("avg(disk_read_bps)", "disk_read_bps"),
    "disk_write_bps": ("avg(disk_write_bps)", "disk_write_bps"),
    "net_rx_bps": ("avg(net_rx_bps)", "net_rx_bps"),
    "net_tx_bps": ("avg(net_tx_bps)", "net_tx_bps"),
    "load1": ("avg(load1)", "load1"),
    "load5": ("avg(load5)", "load5"),
    "load15": ("avg(load15)", "load15"),
}

_ROLLUP_COLUMNS: Final = {
    "cpu_avg": "avg(cpu_avg)",
    "cpu_max": "max(cpu_max)",
    "mem_used_mb": "avg(mem_used_avg_mb)",
    "mem_used_max_mb": "max(mem_used_max_mb)",
    "mem_total_mb": "max(mem_total_mb)",
    "swap_used_mb": "max(swap_used_max_mb)",
    "disk_read_bps": "avg(disk_read_bps_avg)",
    "disk_write_bps": "avg(disk_write_bps_avg)",
    "net_rx_bps": "avg(net_rx_bps_avg)",
    "net_tx_bps": "avg(net_tx_bps_avg)",
    "load1": "avg(load1_avg)",
}

_SPARK_RAW: Final = {
    "cpu": "avg(cpu_avg)",
    "memory": "avg(mem_used_avg_mb::float / nullif(mem_total_mb, 0) * 100)",
    "net": "avg(coalesce(net_rx_bps_avg, 0) + coalesce(net_tx_bps_avg, 0))",
    "disk_io": "avg(coalesce(disk_read_bps_avg, 0) + coalesce(disk_write_bps_avg, 0))",
}


def _summary_query(*, rollup: bool, bounded: bool = False) -> str:
    table, time = ("machine_metrics_5m", "bucket") if rollup else ("machine_metrics", "at")
    cpu = ("cpu_avg", "cpu_avg", "cpu_max")
    memory_used = "mem_used_avg_mb" if rollup else "mem_used_mb"
    percent = f"{memory_used}::float / nullif(mem_total_mb, 0) * 100"
    peak = "mem_used_max_mb::float / nullif(mem_total_mb, 0) * 100"
    load = "load1_avg" if rollup else "load1"
    rx = "net_rx_bps_avg" if rollup else "net_rx_bps"
    tx = "net_tx_bps_avg" if rollup else "net_tx_bps"
    rows = [
        ("cpu", cpu[0], cpu[1], cpu[2]),
        ("memory", percent, percent, peak),
        ("load1", load, load, load),
        ("net_rx", rx, rx, rx),
        ("net_tx", tx, tx, tx),
    ]
    return " UNION ALL ".join(
        f"SELECT '{name}', avg({mean}), percentile_cont(0.95) WITHIN GROUP (ORDER BY {ranked}), "
        f"max({top}) FROM {table} WHERE machine_id = :machine AND {time} >= :since"
        + (f" AND {time} < :until" if bounded else "")
        for name, mean, ranked, top in rows
    )


def _wanted(groups: frozenset[str]) -> list[str]:
    return [name for group in groups if group in GROUP_FIELDS for name in GROUP_FIELDS[group]]


def _number(value: Any) -> float | None:
    return None if value is None else float(value)


class SqlAlchemyMetricsStore(MetricsStore):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(
        self,
        machine_id: uuid.UUID,
        workspace_id: uuid.UUID,
        sample: MetricsSample,
        at: datetime,
    ) -> None:
        disks = json.dumps([disk.model_dump(mode="json") for disk in sample.disks])
        try:
            async with self._session.begin_nested():
                await self._session.execute(
                    _INSERT,
                    {
                        "machine": machine_id,
                        "workspace": workspace_id,
                        "at": at,
                        "interval": sample.interval_seconds,
                        "cpu_avg": sample.cpu_percent_avg,
                        "cpu_max": sample.cpu_percent_max,
                        "load1": sample.load1,
                        "load5": sample.load5,
                        "load15": sample.load15,
                        "mem_used": sample.memory_used_mb,
                        "mem_used_max": sample.memory_used_max_mb,
                        "mem_cached": sample.memory_cached_mb,
                        "mem_total": sample.memory_total_mb,
                        "swap": sample.swap_used_mb,
                        "disk_read": sample.disk_read_bps,
                        "disk_write": sample.disk_write_bps,
                        "net_rx": sample.net_rx_bps,
                        "net_tx": sample.net_tx_bps,
                        "processes": sample.processes,
                        "disks": disks,
                        "cores": sample.cpu_per_core or None,
                    },
                )
                await self._session.execute(
                    _SUMMARY,
                    {
                        "machine": machine_id,
                        "at": at,
                        "cpu": sample.cpu_percent_avg,
                        "mem_used": sample.memory_used_mb,
                        "mem_total": sample.memory_total_mb,
                        "disk": sample.disk_max_used_percent,
                    },
                )
        except Exception:
            logger.warning("a metrics sample of machine %s was dropped", machine_id, exc_info=True)

    async def rollup(self, now: datetime) -> int:
        result = await self._session.execute(_ROLLUP, {"now": now, "bucket": ROLLUP_BUCKET_SECONDS})
        return int(getattr(result, "rowcount", 0))

    async def maintain(self, rollup_days: int) -> None:
        await self._session.execute(
            text("SELECT machine_metrics_maintain(:days)"), {"days": rollup_days}
        )

    async def series(
        self,
        machine_id: uuid.UUID,
        spec: RangeSpec,
        groups: frozenset[str],
        now: datetime,
    ) -> tuple[list[tuple[datetime, dict[str, Any]]], dict[str, list[tuple[datetime, float]]]]:
        names = _wanted(groups)
        since = now - spec.span
        params: dict[str, Any] = {"machine": machine_id, "since": since, "step": spec.step_seconds}
        rows: list[tuple[datetime, dict[str, Any]]] = []
        if names:
            if spec.raw:
                columns = ", ".join(_RAW_COLUMNS[name][1] for name in names)
                query = (
                    f"SELECT at AS bin, {columns} FROM machine_metrics "
                    "WHERE machine_id = :machine AND at >= :since ORDER BY at"
                )
            elif spec.rollup:
                available = [name for name in names if name in _ROLLUP_COLUMNS]
                columns = ", ".join(f"{_ROLLUP_COLUMNS[name]} AS {name}" for name in available)
                names = available
                query = (
                    "SELECT to_timestamp(floor(extract(epoch FROM bucket) / :step) * :step) "
                    f"AS bin, "
                    f"{columns} FROM machine_metrics_5m "
                    "WHERE machine_id = :machine AND bucket >= :since GROUP BY 1 ORDER BY 1"
                    if available
                    else ""
                )
            else:
                columns = ", ".join(f"{_RAW_COLUMNS[name][0]} AS {name}" for name in names)
                query = (
                    f"SELECT to_timestamp(floor(extract(epoch FROM at) / :step) * :step) AS bin, "
                    f"{columns} FROM machine_metrics "
                    "WHERE machine_id = :machine AND at >= :since GROUP BY 1 ORDER BY 1"
                )
            if query:
                result = await self._session.execute(text(query), params)
                rows = [
                    (
                        row[0],
                        {name: _number(value) for name, value in zip(names, row[1:], strict=True)},
                    )
                    for row in result.all()
                ]
        disks: dict[str, list[tuple[datetime, float]]] = {}
        if "disks" in groups:
            disks = await self._disk_series(machine_id, spec, since, params)
        return rows, disks

    async def _disk_series(
        self, machine_id: uuid.UUID, spec: RangeSpec, since: datetime, params: dict[str, Any]
    ) -> dict[str, list[tuple[datetime, float]]]:
        if spec.rollup:
            query = (
                "SELECT d.key AS mount, "
                "to_timestamp(floor(extract(epoch FROM bucket) / :step) * :step) AS bin, "
                "max(d.value::real) FROM machine_metrics_5m, jsonb_each_text(disks_max) d "
                "WHERE machine_id = :machine AND bucket >= :since GROUP BY 1, 2 ORDER BY 1, 2"
            )
        else:
            query = (
                "SELECT e->>'mount' AS mount, "
                "to_timestamp(floor(extract(epoch FROM at) / :step) * :step) AS bin, "
                "max((e->>'used_percent')::real) "
                "FROM machine_metrics, jsonb_array_elements(disks) e "
                "WHERE machine_id = :machine AND at >= :since GROUP BY 1, 2 ORDER BY 1, 2"
            )
        found: dict[str, list[tuple[datetime, float]]] = {}
        for mount, bin_at, used in (await self._session.execute(text(query), params)).all():
            found.setdefault(mount, []).append((bin_at, float(used)))
        return found

    async def summary(
        self, machine_id: uuid.UUID, spec: RangeSpec, now: datetime
    ) -> dict[str, MetricSummary]:
        since = now - spec.span
        query = _summary_query(rollup=spec.rollup)
        result = await self._session.execute(text(query), {"machine": machine_id, "since": since})
        return {
            name: MetricSummary(_number(avg), _number(p95), _number(peak))
            for name, avg, p95, peak in result.all()
        }

    async def window(
        self, machine_id: uuid.UUID, start: datetime, end: datetime
    ) -> tuple[int, dict[str, MetricSummary]]:
        params = {"machine": machine_id, "since": start, "until": end}
        counted = await self._session.execute(
            text(
                "SELECT count(*) FROM machine_metrics_5m "
                "WHERE machine_id = :machine AND bucket >= :since AND bucket < :until"
            ),
            params,
        )
        found = await self._session.execute(text(_summary_query(rollup=True, bounded=True)), params)
        return int(counted.scalar_one()), {
            name: MetricSummary(_number(avg), _number(p95), _number(peak))
            for name, avg, p95, peak in found.all()
        }

    async def disk_hourly(
        self, machine_id: uuid.UUID, since: datetime
    ) -> dict[str, list[tuple[datetime, float]]]:
        result = await self._session.execute(
            text(
                "SELECT d.key, date_trunc('hour', bucket) AS hour, max(d.value::real) "
                "FROM machine_metrics_5m, jsonb_each_text(disks_max) d "
                "WHERE machine_id = :machine AND bucket >= :since GROUP BY 1, 2 ORDER BY 1, 2"
            ),
            {"machine": machine_id, "since": since},
        )
        found: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
        for mount, hour, used in result.all():
            found[mount].append((hour, float(used)))
        return dict(found)

    async def buckets_per_day(self, machine_id: uuid.UUID, since: datetime) -> dict[date, int]:
        result = await self._session.execute(
            text(
                "SELECT (bucket AT TIME ZONE 'UTC')::date AS day, count(*) FROM ("
                "SELECT bucket FROM machine_metrics_5m "
                "WHERE machine_id = :machine AND bucket >= :since "
                "UNION "
                "SELECT date_bin('5 minutes', at, TIMESTAMPTZ '2000-01-01 00:00:00+00') "
                "FROM machine_metrics WHERE machine_id = :machine AND at >= :since"
                ") AS up GROUP BY 1"
            ),
            {"machine": machine_id, "since": since},
        )
        return {day: int(count) for day, count in result.all()}

    async def trend(
        self, machine_id: uuid.UUID, start: datetime, end: datetime
    ) -> list[tuple[datetime, float | None, float | None]]:
        result = await self._session.execute(
            text(
                "SELECT bucket, cpu_avg, "
                "CASE WHEN mem_total_mb > 0 THEN mem_used_avg_mb * 100.0 / mem_total_mb END "
                "FROM machine_metrics_5m "
                "WHERE machine_id = :machine AND bucket >= :since AND bucket < :until "
                "ORDER BY bucket"
            ),
            {"machine": machine_id, "since": start, "until": end},
        )
        return [(at, _number(cpu), _number(memory)) for at, cpu, memory in result.all()]

    async def sparklines(
        self, machine_ids: list[uuid.UUID], metric: str, now: datetime
    ) -> dict[uuid.UUID, list[float | None]]:
        expression = _SPARK_RAW[metric]
        result = await self._session.execute(
            text(
                f"SELECT machine_id, "
                "floor((extract(epoch FROM CAST(:now AS timestamptz)) "
                "- extract(epoch FROM bucket)) / CAST(:step AS integer))::int "
                f"AS age, {expression} "
                "FROM machine_metrics_5m "
                "WHERE machine_id = ANY(:machines) AND bucket >= CAST(:now AS timestamptz) "
                "- make_interval(secs => :span) GROUP BY 1, 2"
            ),
            {
                "now": now,
                "step": SPARKLINE_STEP_SECONDS,
                "span": SPARKLINE_STEP_SECONDS * SPARKLINE_POINTS,
                "machines": machine_ids,
            },
        )
        found: dict[uuid.UUID, list[float | None]] = {
            machine: [None] * SPARKLINE_POINTS for machine in machine_ids
        }
        for machine, age, value in result.all():
            if 0 <= age < SPARKLINE_POINTS and value is not None:
                found[machine][SPARKLINE_POINTS - 1 - age] = float(value)
        return found
