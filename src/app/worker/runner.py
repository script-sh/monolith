from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from dishka import Scope
from opentelemetry import trace
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError

from src.app.application.change_requests.use_cases import SweepRollouts
from src.app.application.common.ports.event_bus import Signal
from src.app.application.common.ports.task_queue import PermanentTaskError
from src.app.application.common.tasks import TaskPolicy
from src.app.application.fleet.alerts import EvaluateAlerts
from src.app.application.fleet.metrics import MaintainMetrics, RollupMetrics
from src.app.application.jobs.deliver_notifications import DeliverNotifications
from src.app.application.machine_jobs.use_cases import ReapJobs
from src.app.core.logging.logger import get_logger

if TYPE_CHECKING:
    from pathlib import Path

    from dishka import AsyncContainer

    from src.app.application.common.ports.event_bus import EventBus
    from src.app.application.common.ports.task_queue import ClaimedTask, TaskStore
    from src.app.application.common.tasks import Registration, TaskRegistry

logger = get_logger(__name__)
_tracer = trace.get_tracer(__name__)

DEFAULT_POLICY = TaskPolicy()


def _describe(error: Exception) -> str:
    """What a failed attempt records in `tasks.last_error`. A database error's text carries the
    statement and, from the driver, the offending values (`Key (email)=(...)`), so only its
    class and SQLSTATE are kept."""
    if isinstance(error, DBAPIError):
        state = getattr(error.orig, "sqlstate", None) or "unknown"
        return f"{type(error).__name__}: sqlstate {state}"
    return f"{type(error).__name__}: {error}"


@dataclass(frozen=True, slots=True)
class WorkerConfig:
    concurrency: int = 4
    poll_seconds: float = 5.0
    notifications_seconds: float = 15.0
    reap_jobs_seconds: float = 30.0
    metrics_seconds: float = 300.0
    alerts_seconds: float = 60.0
    metrics_maintain_seconds: float = 3600.0
    shutdown_seconds: float = 30.0
    health_file: Path | None = None


class Worker:
    def __init__(
        self,
        container: AsyncContainer,
        store: TaskStore,
        bus: EventBus,
        registry: TaskRegistry,
        config: WorkerConfig,
    ) -> None:
        self._container = container
        self._store = store
        self._bus = bus
        self._registry = registry
        self._config = config
        self._running: dict[asyncio.Task[None], ClaimedTask] = {}
        self._by_kind: dict[str, int] = {}
        self._freed = asyncio.Event()

    async def run(self, stop: asyncio.Event) -> None:
        loops = [
            asyncio.create_task(self._deliver_loop(stop)),
            asyncio.create_task(self._reap_jobs_loop(stop)),
            asyncio.create_task(self._metrics_loop(stop)),
            asyncio.create_task(self._alerts_loop(stop)),
        ]
        try:
            await self._task_loop(stop)
        finally:
            for loop in loops:
                loop.cancel()
            for loop in loops:
                with contextlib.suppress(asyncio.CancelledError):
                    await loop
            await self._shut_down()

    async def drain(self) -> int:
        ran = 0
        while True:
            claimed = await self._claim_due()
            if not claimed:
                return ran
            for task in claimed:
                await self._execute(task)
                ran += 1

    async def deliver_notifications(self) -> None:
        async with self._container(scope=Scope.REQUEST) as scope:
            deliver = await scope.get(DeliverNotifications)
            await deliver.execute()

    async def reap_jobs(self) -> int:
        async with self._container(scope=Scope.REQUEST) as scope:
            reap = await scope.get(ReapJobs)
            return await reap.execute()

    async def rollup_metrics(self) -> int:
        async with self._container(scope=Scope.REQUEST) as scope:
            rollup = await scope.get(RollupMetrics)
            return await rollup.execute()

    async def maintain_metrics(self) -> None:
        async with self._container(scope=Scope.REQUEST) as scope:
            maintain = await scope.get(MaintainMetrics)
            await maintain.execute()

    async def evaluate_alerts(self) -> None:
        async with self._container(scope=Scope.REQUEST) as scope:
            evaluate = await scope.get(EvaluateAlerts)
            await evaluate.execute()

    async def _alerts_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.evaluate_alerts()
            except Exception:
                logger.exception("Evaluating alerts failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), self._config.alerts_seconds)

    async def _metrics_loop(self, stop: asyncio.Event) -> None:
        next_maintenance = 0.0
        while not stop.is_set():
            if time.monotonic() >= next_maintenance:
                try:
                    await self.maintain_metrics()
                    next_maintenance = time.monotonic() + self._config.metrics_maintain_seconds
                except Exception:
                    logger.exception("Maintaining metrics partitions failed")
            try:
                await self.rollup_metrics()
            except Exception:
                logger.exception("Rolling up metrics failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), self._config.metrics_seconds)

    async def sweep_rollouts(self) -> int:
        async with self._container(scope=Scope.REQUEST) as scope:
            sweep = await scope.get(SweepRollouts)
            return await sweep.execute()

    async def _reap_jobs_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.reap_jobs()
            except Exception:
                logger.exception("Reaping jobs failed")
            try:
                await self.sweep_rollouts()
            except Exception:
                logger.exception("Sweeping rollouts failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), self._config.reap_jobs_seconds)

    async def _task_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            self._beat()
            try:
                await self._store.reap(self._registry.leasing(), DEFAULT_POLICY.leasing)
                for task in await self._claim_due():
                    self._start(task)
            except Exception:
                logger.exception("The worker's tick failed")
            await self._sleep(stop)

    async def _deliver_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.deliver_notifications()
            except Exception:
                logger.exception("Notification delivery failed")
            await self._bus.wait({Signal.NOTIFICATIONS}, self._config.notifications_seconds)

    async def _claim_due(self) -> list[ClaimedTask]:
        claimed: list[ClaimedTask] = []
        for registration in self._registry.registrations:
            free = self._free_slots(registration, len(claimed))
            if free <= 0:
                continue
            claimed.extend(
                await self._store.claim(
                    registration.kind,
                    free,
                    registration.policy.lease,
                    fair=registration.policy.fair,
                )
            )
        return claimed

    def _free_slots(self, registration: Registration, just_claimed: int) -> int:
        total = self._config.concurrency - len(self._running) - just_claimed
        cap = registration.policy.concurrency
        if cap is None:
            return total
        return min(total, cap - self._by_kind.get(registration.kind, 0))

    def _start(self, task: ClaimedTask) -> None:
        runner = asyncio.create_task(self._guarded(task))
        self._running[runner] = task
        self._by_kind[task.kind] = self._by_kind.get(task.kind, 0) + 1
        runner.add_done_callback(self._finished)

    def _finished(self, runner: asyncio.Task[None]) -> None:
        task = self._running.pop(runner)
        self._by_kind[task.kind] -= 1
        self._freed.set()

    async def _guarded(self, claimed: ClaimedTask) -> None:
        try:
            await self._execute(claimed)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Task %s %s could not be settled", claimed.kind, claimed.id)

    async def _execute(self, claimed: ClaimedTask) -> None:
        registration = self._registry[claimed.kind]
        policy = registration.policy
        try:
            task = registration.task.model_validate(claimed.payload)
        except ValidationError as error:
            await self._bury(claimed, f"payload: {error}")
            return
        extender = asyncio.create_task(self._keep_leased(claimed, policy))
        try:
            with _tracer.start_as_current_span(
                "task", attributes={"task.kind": claimed.kind, "task.id": str(claimed.id)}
            ):
                async with self._container(scope=Scope.REQUEST) as scope:
                    handler = await scope.get(registration.handler)
                    await handler.handle(task)
        except asyncio.CancelledError:
            await self._store.release(claimed)
            raise
        except PermanentTaskError as error:
            await self._bury(claimed, f"permanent: {error}")
        except Exception as error:
            await self._retry_or_bury(claimed, policy, error)
        else:
            await self._store.finish(claimed)
        finally:
            extender.cancel()

    async def _retry_or_bury(
        self, claimed: ClaimedTask, policy: TaskPolicy, error: Exception
    ) -> None:
        wait = policy.leasing.wait_after(claimed.attempts)
        described = _describe(error)
        if wait is None:
            await self._bury(claimed, described)
            return
        logger.warning("Task %s %s failed, retrying: %s", claimed.kind, claimed.id, described)
        await self._store.fail(claimed, described, wait)

    async def _bury(self, claimed: ClaimedTask, reason: str) -> None:
        logger.error("Task %s %s is dead: %s", claimed.kind, claimed.id, reason)
        await self._store.fail(claimed, reason, None)

    async def _keep_leased(self, claimed: ClaimedTask, policy: TaskPolicy) -> None:
        interval = policy.lease.total_seconds() / 3
        while True:
            await asyncio.sleep(interval)
            if not await self._store.extend(claimed, policy.lease):
                logger.warning("Task %s %s lost its lease", claimed.kind, claimed.id)
                return

    async def _sleep(self, stop: asyncio.Event) -> None:
        self._freed.clear()
        waiters = [
            asyncio.create_task(self._bus.wait({Signal.TASKS}, self._config.poll_seconds)),
            asyncio.create_task(self._freed.wait()),
            asyncio.create_task(stop.wait()),
        ]
        try:
            await asyncio.wait(
                waiters, timeout=self._config.poll_seconds, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            for waiter in waiters:
                waiter.cancel()

    async def _shut_down(self) -> None:
        if not self._running:
            return
        _, pending = await asyncio.wait(list(self._running), timeout=self._config.shutdown_seconds)
        for runner in pending:
            runner.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def _beat(self) -> None:
        if self._config.health_file is None:
            return
        try:
            self._config.health_file.touch()
        except OSError:
            logger.warning("Could not touch the health file %s", self._config.health_file)


def healthy(health_file: Path, max_age_seconds: float) -> bool:
    try:
        return time.time() - health_file.stat().st_mtime <= max_age_seconds
    except OSError:
        return False
