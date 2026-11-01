from __future__ import annotations

import argparse
import asyncio
import signal
import sys
from pathlib import Path
from typing import Final

from src.app.application.common.ports.event_bus import EventBus
from src.app.application.common.ports.task_queue import TaskStore
from src.app.core import telemetry
from src.app.core.config.settings import get_settings
from src.app.core.di.container import make_container
from src.app.core.logging.logger import configure_logging, get_logger
from src.app.worker.registry import task_registry
from src.app.worker.runner import Worker, WorkerConfig, healthy

logger = get_logger(__name__)

HEALTH_MAX_AGE_SECONDS: Final = 60.0


async def _run() -> int:
    settings = get_settings()
    provider = telemetry.tracing(telemetry.WORKER, settings.platform.otel_endpoint)
    if provider is not None:
        telemetry.instrument(provider)
    container = make_container(settings)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for received in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(received, stop.set)
    try:
        worker = Worker(
            container,
            await container.get(TaskStore),
            await container.get(EventBus),
            task_registry(),
            WorkerConfig(
                concurrency=settings.worker.concurrency,
                poll_seconds=settings.worker.poll_seconds,
                notifications_seconds=settings.worker.notifications_seconds,
                shutdown_seconds=settings.worker.shutdown_seconds,
                health_file=Path(settings.worker.health_file),
            ),
        )
        logger.info("Worker started")
        await worker.run(stop)
        logger.info("Worker stopped")
    finally:
        await container.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.app.worker")
    parser.add_argument("--check", action="store_true")
    arguments = parser.parse_args(argv)
    if arguments.check:
        return 0 if healthy(Path(get_settings().worker.health_file), HEALTH_MAX_AGE_SECONDS) else 1
    configure_logging()
    return asyncio.run(_run())


if __name__ == "__main__":
    sys.exit(main())
