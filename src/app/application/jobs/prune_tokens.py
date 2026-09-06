from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from src.app.core.logging.logger import get_logger

if TYPE_CHECKING:
    from src.app.application.common.ports.advisory_lock import AdvisoryLock
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )

logger = get_logger(__name__)

LOCK_NAME: Final = "job:prune-tokens"
# Kept past expiry on purpose: pruning to the exact moment would make a replayed expired
# token indistinguishable from an unknown one, and that difference is worth a week.
FORENSIC_TAIL_DAYS: Final = 7


@dataclass(frozen=True, slots=True)
class PruneReport:
    pruned: int
    skipped_locked: bool = False


class PruneRefreshTokens:
    """`refresh_tokens` only ever grew: every login added a row nothing removed."""

    def __init__(
        self,
        refresh_tokens: RefreshTokenRepository,
        lock: AdvisoryLock,
        unit_of_work: UnitOfWork,
        batch_size: int = 1000,
    ) -> None:
        self._refresh_tokens = refresh_tokens
        self._lock = lock
        self._unit_of_work = unit_of_work
        self._batch_size = batch_size

    async def execute(self, now: datetime | None = None) -> PruneReport:
        if not await self._lock.try_acquire(LOCK_NAME):
            logger.info("Prune already running elsewhere; skipping this run")
            return PruneReport(pruned=0, skipped_locked=True)

        cutoff = (now or datetime.now(UTC)) - timedelta(days=FORENSIC_TAIL_DAYS)
        pruned = 0
        while True:
            deleted = await self._refresh_tokens.delete_expired_before(cutoff, self._batch_size)
            await self._unit_of_work.commit()
            pruned += deleted
            if deleted < self._batch_size:
                break

        if pruned:
            logger.info("Pruned %d expired refresh token(s)", pruned)
        return PruneReport(pruned=pruned)
