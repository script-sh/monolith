"""A run reports back; its owner reads the history (`RUN_HISTORY_SPEC.md`).

The report goes through the pull's own access policy, so whoever could not pull a version cannot
write into its history either, and a refusal is the same 404.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.policies.access_policy import (
    PullContext,
    assert_can_access,
    assert_can_pull,
)
from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.core.errors.base import NotFoundError, TooManyRequestsError
from src.app.core.logging.logger import get_logger
from src.app.domain.playbooks.errors.playbook_errors import PlaybookNotFoundError
from src.app.domain.users.entities.api_token import hash_secret, looks_like_a_token

if TYPE_CHECKING:
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.playbooks.repositories.ip_rule_repository import IpRuleRepository
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.repositories.run_repository import RunRepository
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.playbooks.value_objects.run_report import RecordedRun, RunReport
    from src.app.domain.users.repositories.api_token_repository import ApiTokenRepository
    from src.app.domain.users.value_objects.user_id import UserId

logger = get_logger(__name__)

_KEY: Final = "runs:ip"
REPORTS_PER_ADDRESS: Final = 30
REPORT_WINDOW_SECONDS: Final = 3600
MAX_LISTED_RUNS: Final = 100


class RecordRun:
    def __init__(
        self,
        versions: VersionRepository,
        rules: IpRuleRepository,
        tokens: ApiTokenRepository,
        runs: RunRepository,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._versions = versions
        self._rules = rules
        self._tokens = tokens
        self._runs = runs
        self._limiter = limiter
        self._unit_of_work = unit_of_work

    async def execute(self, report: RunReport, *, bearer: str | None) -> None:
        """A revoked version still accepts reports: the run happened before the revocation was
        read, and its owner wants to know how it went."""
        await self._throttle(report.client_ip)

        found = await self._versions.for_pull(report.version_id)
        if found is None:
            raise NotFoundError("No such script.")
        _, playbook = found
        rules = await self._rules.for_playbook(playbook.id)
        token_hash = (
            hash_secret(bearer) if bearer is not None and looks_like_a_token(bearer) else None
        )
        token_owner = None if token_hash is None else await self._tokens.owner_of(token_hash)
        assert_can_pull(
            PullContext(
                client_ip=report.client_ip,
                token_owner=None if token_owner is None else token_owner.value,
            ),
            playbook,
            rules,
        )

        await self._runs.add(report)
        await self._unit_of_work.commit()

    async def _throttle(self, client_ip: str | None) -> None:
        """Fails open, like the pull it follows."""
        try:
            decision = await self._limiter.consume(
                f"{_KEY}:{client_ip}",
                limit=REPORTS_PER_ADDRESS,
                window_seconds=REPORT_WINDOW_SECONDS,
            )
        except RateLimiterUnavailableError:
            logger.warning("Rate limiter unavailable; accepting a run report unthrottled")
            return
        if not decision.allowed:
            raise TooManyRequestsError("Too many run reports.", decision.retry_after_seconds)


class ListRuns:
    def __init__(self, playbooks: PlaybookRepository, runs: RunRepository) -> None:
        self._playbooks = playbooks
        self._runs = runs

    async def execute(
        self, actor: UserId, playbook_id: PlaybookId, *, limit: int
    ) -> list[RecordedRun]:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can_access(actor, playbook)
        return await self._runs.for_playbook(playbook_id, min(limit, MAX_LISTED_RUNS))
