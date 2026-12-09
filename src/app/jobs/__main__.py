"""Maintenance sweeps, run externally rather than on a timer inside the API.

An in-process scheduler would run in every replica and duplicate the work; this is one
entrypoint a systemd timer, a compose profile or a Kubernetes CronJob invokes.

    python -m src.app.jobs purge-accounts
    python -m src.app.jobs prune-tokens
    python -m src.app.jobs analyze-pending
    python -m src.app.jobs prune-pulls
    python -m src.app.jobs prune-activity
    python -m src.app.jobs deliver-notifications
    python -m src.app.jobs scan-packages
    python -m src.app.jobs prune-tasks
    python -m src.app.jobs prune-blobs
    python -m src.app.jobs prune-jobs
    python -m src.app.jobs operator-events
    python -m src.app.jobs ai-usage
    python -m src.app.jobs refresh-ai-catalogs
    python -m src.app.jobs sign-existing
    python -m src.app.jobs tasks-dead
    python -m src.app.jobs tasks-retry <id>
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import timedelta
from typing import Final
from uuid import UUID

from dishka import Scope

from src.app.application.ai.budget import MaintainAiUsage
from src.app.application.ai.catalog import RefreshStaleCatalogs
from src.app.application.common.ports.blob_store import BlobSweep
from src.app.application.common.ports.task_queue import TaskStore
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.application.jobs.deliver_notifications import DeliverNotifications
from src.app.application.jobs.prune_activity import PruneActivity
from src.app.application.jobs.prune_pulls import PrunePullEvents
from src.app.application.jobs.prune_tokens import PruneRefreshTokens
from src.app.application.jobs.purge_accounts import PurgeAccounts
from src.app.application.jobs.scan_packages import ScanPackages
from src.app.application.jobs.sign_existing import SignExisting, SigningOffError
from src.app.application.machine_jobs.use_cases import PruneJobs
from src.app.application.playbooks.use_cases.analyze_version import AnalyzePending
from src.app.core import telemetry
from src.app.core.config.settings import get_settings
from src.app.core.di.container import make_container
from src.app.core.logging.logger import configure_logging, get_logger
from src.app.domain.operators.operator import OperatorEventLog

logger = get_logger(__name__)

PURGE: Final = "purge-accounts"
PRUNE: Final = "prune-tokens"
ANALYZE: Final = "analyze-pending"
PRUNE_PULLS: Final = "prune-pulls"
PRUNE_ACTIVITY: Final = "prune-activity"
DELIVER: Final = "deliver-notifications"
SCAN: Final = "scan-packages"
PRUNE_TASKS: Final = "prune-tasks"
TASKS_DEAD: Final = "tasks-dead"
TASKS_RETRY: Final = "tasks-retry"
PRUNE_BLOBS: Final = "prune-blobs"
PRUNE_JOBS: Final = "prune-jobs"
OPERATOR_EVENTS: Final = "operator-events"
AI_USAGE: Final = "ai-usage"
AI_CATALOGS: Final = "refresh-ai-catalogs"
SIGN_EXISTING: Final = "sign-existing"
BLOB_GRACE: Final = timedelta(days=1)
DONE_KEPT: Final = timedelta(days=7)
DEAD_KEPT: Final = timedelta(days=30)
DEAD_LISTED: Final = 100


async def _tasks(command: str, task_id: UUID | None) -> int:
    container = make_container(get_settings())
    try:
        store = await container.get(TaskStore)
        if command == PRUNE_TASKS:
            pruned = await store.prune(DONE_KEPT, DEAD_KEPT)
            logger.info("task prune finished: %s task(s)", pruned)
            return 0
        if command == TASKS_DEAD:
            for dead in await store.dead(DEAD_LISTED):
                print(dead.id, dead.kind, dead.attempts, dead.finished_at, dead.last_error)
            return 0
        if task_id is None or not await store.retry(task_id):
            logger.error("no dead task %s", task_id)
            return 1
        logger.info("task %s requeued", task_id)
        return 0
    finally:
        await container.close()


async def _prune_blobs() -> int:
    container = make_container(get_settings())
    try:
        swept = await (await container.get(BlobSweep)).sweep(BLOB_GRACE)
        logger.info("blob prune finished: %s blob(s)", swept)
        return 0
    finally:
        await container.close()


async def _run(command: str) -> int:
    container = make_container(get_settings())
    try:
        async with container(scope=Scope.REQUEST) as scope:
            if command == PURGE:
                report = await (await scope.get(PurgeAccounts)).execute()
                logger.info("purge finished: %s", report)
            elif command == ANALYZE:
                analysed = await (await scope.get(AnalyzePending)).execute()
                logger.info("analysis sweep finished: %s version(s)", analysed)
            elif command == PRUNE_PULLS:
                report_pulls = await (await scope.get(PrunePullEvents)).execute()
                logger.info("pull prune finished: %s", report_pulls)
            elif command == DELIVER:
                delivered = await (await scope.get(DeliverNotifications)).execute()
                logger.info("delivery finished: %s", delivered)
            elif command == SCAN:
                scanned = await (await scope.get(ScanPackages)).execute()
                logger.info("package scan finished: %s", scanned)
            elif command == OPERATOR_EVENTS:
                await (await scope.get(OperatorEventLog)).maintain()
                await (await scope.get(UnitOfWork)).commit()
                logger.info("operator event partitions maintained")
            elif command == AI_USAGE:
                converted = await (await scope.get(MaintainAiUsage)).execute()
                logger.info("ai usage maintained: %s unsettled reservation(s) counted", converted)
            elif command == AI_CATALOGS:
                sweep = await (await scope.get(RefreshStaleCatalogs)).execute()
                logger.info(
                    "ai catalogs: %s refresh(es) queued, %s row(s) pruned",
                    sweep.enqueued,
                    sweep.pruned,
                )
            elif command == SIGN_EXISTING:
                try:
                    signed = await (await scope.get(SignExisting)).execute()
                except SigningOffError:
                    logger.error("SIGNING_KEY is not set; nothing can be signed")
                    return 1
                logger.info("signing backfill finished: %s version(s)", signed)
            elif command == PRUNE_JOBS:
                pruned_jobs = await (await scope.get(PruneJobs)).execute()
                logger.info("job prune finished: %s job(s)", pruned_jobs)
            elif command == PRUNE_ACTIVITY:
                report_activity = await (await scope.get(PruneActivity)).execute()
                logger.info("activity prune finished: %s", report_activity)
            else:
                report_pruned = await (await scope.get(PruneRefreshTokens)).execute()
                logger.info("prune finished: %s", report_pruned)
    finally:
        await container.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.app.jobs")
    parser.add_argument(
        "command",
        choices=[
            PURGE,
            PRUNE,
            ANALYZE,
            PRUNE_PULLS,
            PRUNE_ACTIVITY,
            DELIVER,
            SCAN,
            PRUNE_TASKS,
            TASKS_DEAD,
            TASKS_RETRY,
            PRUNE_BLOBS,
            PRUNE_JOBS,
            OPERATOR_EVENTS,
            AI_USAGE,
            AI_CATALOGS,
            SIGN_EXISTING,
        ],
    )
    parser.add_argument("task_id", nargs="?", type=UUID)
    arguments = parser.parse_args(argv)

    configure_logging()
    provider = telemetry.tracing(telemetry.JOBS, get_settings().platform.otel_endpoint)
    if provider is not None:
        telemetry.instrument(provider)
    if arguments.command == PRUNE_BLOBS:
        return asyncio.run(_prune_blobs())
    if arguments.command in {PRUNE_TASKS, TASKS_DEAD, TASKS_RETRY}:
        return asyncio.run(_tasks(arguments.command, arguments.task_id))
    return asyncio.run(_run(arguments.command))


if __name__ == "__main__":
    sys.exit(main())
