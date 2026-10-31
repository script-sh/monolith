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
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Final

from dishka import Scope

from src.app.application.jobs.deliver_notifications import DeliverNotifications
from src.app.application.jobs.prune_activity import PruneActivity
from src.app.application.jobs.prune_pulls import PrunePullEvents
from src.app.application.jobs.prune_tokens import PruneRefreshTokens
from src.app.application.jobs.purge_accounts import PurgeAccounts
from src.app.application.jobs.scan_packages import ScanPackages
from src.app.application.playbooks.use_cases.analyze_version import AnalyzePending
from src.app.core.config.settings import get_settings
from src.app.core.di.container import make_container
from src.app.core.logging.logger import configure_logging, get_logger

logger = get_logger(__name__)

PURGE: Final = "purge-accounts"
PRUNE: Final = "prune-tokens"
ANALYZE: Final = "analyze-pending"
PRUNE_PULLS: Final = "prune-pulls"
PRUNE_ACTIVITY: Final = "prune-activity"
DELIVER: Final = "deliver-notifications"
SCAN: Final = "scan-packages"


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
        "command", choices=[PURGE, PRUNE, ANALYZE, PRUNE_PULLS, PRUNE_ACTIVITY, DELIVER, SCAN]
    )
    arguments = parser.parse_args(argv)

    configure_logging()
    return asyncio.run(_run(arguments.command))


if __name__ == "__main__":
    sys.exit(main())
