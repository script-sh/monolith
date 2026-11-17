from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from src.app.assistant.runner import TurnRunner
    from src.app.assistant.settings import AssistantProcessSettings
    from src.app.assistant.signals import Signals
    from src.app.assistant.store import Lease, Store

logger = logging.getLogger(__name__)


class Worker:
    def __init__(
        self,
        settings: AssistantProcessSettings,
        store: Store,
        saver: AsyncPostgresSaver,
        runner: TurnRunner,
        signals: Signals,
    ) -> None:
        self._settings = settings
        self._store = store
        self._saver = saver
        self._runner = runner
        self._signals = signals
        self._stopping = asyncio.Event()

    def stop(self) -> None:
        self._stopping.set()

    async def execute(self, lease: Lease) -> None:
        turn = asyncio.create_task(self._runner.run(lease))
        beat = asyncio.create_task(self._beat(lease, turn))
        try:
            await turn
        except asyncio.CancelledError:
            if not turn.cancelled():
                raise
        except Exception:
            logger.exception("Wake-up %s crashed", lease.wakeup_id)
        finally:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beat

    async def _beat(self, lease: Lease, turn: asyncio.Task[None]) -> None:
        while True:
            await asyncio.sleep(self._settings.lease_extend_seconds)
            try:
                extended = await self._store.extend(lease, self._settings.lease_seconds)
            except Exception:
                logger.warning("Could not extend the lease of wake-up %s", lease.wakeup_id)
                continue
            if not extended:
                logger.warning("Wake-up %s lost its lease; aborting the turn", lease.wakeup_id)
                turn.cancel()
                return

    async def sweep(self) -> None:
        reaped = await self._store.reap()
        for chat in reaped.failed_chats:
            await self._signals.announce(chat)
        if reaped.requeued or reaped.done or reaped.dead:
            logger.warning(
                "Lapsed leases: %s requeued, %s done, %s dead",
                reaped.requeued,
                reaped.done,
                reaped.dead,
            )

    async def retire(self) -> None:
        threads = await self._store.retire(self._settings.retention_days)
        for thread in threads:
            await self._saver.adelete_thread(str(thread))

    async def serve(self) -> None:
        slots = asyncio.Semaphore(self._settings.concurrency)
        running: set[asyncio.Task[None]] = set()
        next_retention = 0.0
        loop = asyncio.get_running_loop()
        while not self._stopping.is_set():
            try:
                await self.sweep()
                if loop.time() >= next_retention:
                    await self.retire()
                    next_retention = loop.time() + self._settings.retention_seconds
            except Exception:
                logger.exception("Maintenance failed")
            await self._claim_all(slots, running)
            await self._signals.wait(self._settings.poll_seconds)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    async def _claim_all(self, slots: asyncio.Semaphore, running: set[asyncio.Task[None]]) -> None:
        while not self._stopping.is_set() and not slots.locked():
            try:
                lease = await self._store.claim(
                    self._settings.turns_per_person, self._settings.lease_seconds
                )
            except Exception:
                logger.exception("Claiming a wake-up failed")
                return
            if lease is None:
                return
            await slots.acquire()
            task = asyncio.create_task(self._slot(lease, slots))
            running.add(task)
            task.add_done_callback(running.discard)

    async def _slot(self, lease: Lease, slots: asyncio.Semaphore) -> None:
        try:
            await self.execute(lease)
        finally:
            slots.release()
