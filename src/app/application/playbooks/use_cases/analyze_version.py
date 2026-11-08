"""The advisory review of a published version (`ANALYSIS_SPEC.md`).

Run by the worker, from the task a publish enqueues, and by the sweep that repairs
what a restart dropped. Nothing here is on the path of a publish or a pull.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from src.app.application.ai.resolve import REFUSALS, public_identity
from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.ai_models import Caller, ProviderError, RouteSource
from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.application.common.ports.step_generator import GeneratorUnavailableError
from src.app.application.common.ports.version_analyzer import AnalysisRequest
from src.app.application.playbooks.tasks import schedule_analysis
from src.app.core.logging.logger import get_logger
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import ProviderFailure
from src.app.domain.playbooks.errors.generation_errors import AnalysisNotRetryableError
from src.app.domain.playbooks.errors.playbook_errors import VersionNotFoundError
from src.app.domain.playbooks.value_objects.analysis import (
    AnalysisFinding,
    AnalysisStatus,
    Category,
    Severity,
    VersionAnalysis,
    content_key,
)
from src.app.domain.workspaces.notifications import NotificationEvent

if TYPE_CHECKING:
    from src.app.application.ai.resolve import ResolveModel
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.ai_models import AiAdapters, Route
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.application.common.ports.task_queue import TaskQueue
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.common.ports.version_analyzer import (
        AnalysisAnswer,
        AnalyzerFinding,
        VersionAnalyzer,
    )
    from src.app.application.workspaces.notifications import Notifier
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.repositories.analysis_repository import AnalysisRepository
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.identifiers import VersionId
    from src.app.domain.steps.repositories.step_repository import StepRepository
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.value_objects import WorkspaceId

logger = get_logger(__name__)

# NOTIFICATIONS_SPEC N2: what "danger" means for a notification.
DANGER: Final = frozenset({Severity.HIGH, Severity.CRITICAL})

_KEY: Final = "analysis:user"
WINDOW_SECONDS: Final = 86_400
SKIPPING_REASONS: Final = frozenset(
    {ProviderFailure.INSUFFICIENT_FUNDS, ProviderFailure.INVALID_KEY}
)
SWEEP_AGE: Final = timedelta(days=7)
SWEEP_BATCH: Final = 100
MAX_FINDINGS: Final = 30
MAX_MESSAGE: Final = 400
MAX_SUMMARY: Final = 1000


def key_of(version: PlaybookVersion) -> str:
    return content_key(
        ",".join(target.value for target in version.targets.values),
        version.context.model_dump(mode="json", exclude_none=True),
        [
            (step.step_hash.value, step.context.model_dump(mode="json", exclude_none=True))
            for step in version.steps
        ],
    )


def _findings(raw: tuple[AnalyzerFinding, ...], step_count: int) -> tuple[AnalysisFinding, ...]:
    """Unknown severities and categories are coerced rather than dropped - a finding the model
    mislabelled is still a finding - and a step index outside the version becomes null."""
    kept: list[AnalysisFinding] = []
    for finding in raw[:MAX_FINDINGS]:
        message = finding.message.strip()[:MAX_MESSAGE]
        if not message:
            continue
        try:
            severity = Severity(finding.severity)
        except ValueError:
            severity = Severity.MEDIUM
        try:
            category = Category(finding.category)
        except ValueError:
            category = Category.OTHER
        index = finding.step_index
        if index is not None and not 0 <= index < step_count:
            index = None
        kept.append(AnalysisFinding(index, severity, category, message))
    return tuple(kept)


def _dangerous(analysis: VersionAnalysis) -> bool:
    return analysis.status is AnalysisStatus.COMPLETED and analysis.verdict in DANGER


class AnalyzeVersion:
    def __init__(
        self,
        versions: VersionRepository,
        steps: StepRepository,
        analyses: AnalysisRepository,
        resolve: ResolveModel,
        adapters: AiAdapters,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
        notifier: Notifier,
        *,
        daily_limit: int,
    ) -> None:
        self._notifier = notifier
        self._versions = versions
        self._steps = steps
        self._analyses = analyses
        self._resolve = resolve
        self._adapters = adapters
        self._limiter = limiter
        self._unit_of_work = unit_of_work
        self._daily_limit = daily_limit

    async def execute(self, version_id: VersionId) -> None:
        found = await self._versions.get_with_playbook(version_id)
        if found is None:
            return
        version, playbook = found
        route, refused = await self._route(playbook.workspace_id)
        if route is None and not refused:
            return

        analysis = await self._analyses.claim(version_id, key_of(version))
        if analysis is None or analysis.status is not AnalysisStatus.PENDING:
            await self._unit_of_work.commit()
            return

        if route is None:
            analysis.skip()
        else:
            await self._judge(analysis, version, route, playbook.user_id)

        await self._analyses.save(analysis)
        if _dangerous(analysis):
            await self._notifier.emit(
                playbook.workspace_id,
                NotificationEvent.ANALYSIS_DANGER,
                {
                    "playbook_id": str(playbook.id.value),
                    "title": playbook.title.value,
                    "version_id": str(version.id.value),
                    "version_number": version.version_number,
                    "verdict": None if analysis.verdict is None else analysis.verdict.value,
                    "summary": analysis.summary,
                },
            )
        await self._unit_of_work.commit()

    async def _route(self, workspace_id: WorkspaceId) -> tuple[Route | None, bool]:
        try:
            route = await self._resolve.resolve(
                workspace_id, Purpose.ANALYZE, platform_allowed=True
            )
        except REFUSALS:
            return None, True
        return route, False

    async def _judge(
        self,
        analysis: VersionAnalysis,
        version: PlaybookVersion,
        route: Route,
        owner: UserId,
    ) -> None:
        analyzer = self._adapters.analyzer(route, Caller())
        shared = await self._analyses.completed_with(analysis.content_key, analyzer.identity)
        if shared is not None:
            analysis.complete(
                analyzer=analyzer.identity,
                verdict=shared.verdict or Severity.INFO,
                risk_score=shared.risk_score or 0,
                summary=shared.summary or "",
                findings=shared.findings,
            )
        elif route.source is RouteSource.PLATFORM and not await self._allowed(owner):
            analysis.skip()
        else:
            await self._ask(analysis, version, analyzer)

    async def _allowed(self, owner: UserId) -> bool:
        """Fails closed (V7): an outage of the limiter must not make the provider unmetered."""
        try:
            decision = await self._limiter.consume(
                f"{_KEY}:{owner.value}", limit=self._daily_limit, window_seconds=WINDOW_SECONDS
            )
        except RateLimiterUnavailableError:
            return False
        return decision.allowed

    async def _ask(
        self, analysis: VersionAnalysis, version: PlaybookVersion, analyzer: VersionAnalyzer
    ) -> None:
        stored = await self._steps.get_many([step.step_hash for step in version.steps])
        request = AnalysisRequest(
            targets=tuple(target.value for target in version.targets.values),
            context=version.context.model_dump(mode="json", exclude_none=True),
            steps=tuple(dict(stored[step.step_hash].payload) for step in version.steps),
        )
        try:
            answer = await analyzer.analyze(request)
        except REFUSALS as failure:
            logger.warning("Version analyzer refused: %s", failure.code)
            analysis.skip()
            return
        except ProviderError as failure:
            logger.warning("Version analyzer failed: %s", failure)
            if failure.reason in SKIPPING_REASONS:
                analysis.skip()
            else:
                analysis.attempt_failed()
            return
        except GeneratorUnavailableError as failure:
            logger.warning("Version analyzer failed: %s", failure)
            analysis.attempt_failed()
            return
        self._record(analysis, answer, len(version.steps), analyzer.identity)

    @staticmethod
    def _record(
        analysis: VersionAnalysis, answer: AnalysisAnswer, step_count: int, identity: str
    ) -> None:
        try:
            proposed = Severity(answer.verdict)
        except ValueError:
            proposed = Severity.INFO
        analysis.complete(
            analyzer=identity,
            verdict=proposed,
            risk_score=answer.risk_score,
            summary=answer.summary.strip()[:MAX_SUMMARY],
            findings=_findings(answer.findings, step_count),
        )


@dataclass(frozen=True, slots=True)
class AnalysisDTO:
    status: str
    verdict: str | None
    risk_score: int | None
    summary: str | None
    findings: tuple[AnalysisFinding, ...]
    analyzer: str | None


def _dto(analysis: VersionAnalysis) -> AnalysisDTO:
    return AnalysisDTO(
        status=analysis.status.value,
        verdict=None if analysis.verdict is None else analysis.verdict.value,
        risk_score=analysis.risk_score,
        summary=analysis.summary,
        findings=analysis.findings,
        analyzer=public_identity(analysis.analyzer),
    )


class GetAnalysis:
    def __init__(
        self,
        versions: VersionRepository,
        analyses: AnalysisRepository,
        resolve: ResolveModel,
    ) -> None:
        self._versions = versions
        self._analyses = analyses
        self._resolve = resolve

    async def execute(self, actor: Principal, version_id: VersionId) -> AnalysisDTO:
        found = await self._versions.get_with_playbook(version_id)
        if found is None:
            raise VersionNotFoundError
        assert_can(actor, found[1].workspace_id, Permission.VIEW)
        analysis = await self._analyses.get(version_id)
        if analysis is not None:
            return _dto(analysis)
        route = await self._resolve.usable(
            found[1].workspace_id, Purpose.ANALYZE, platform_allowed=True
        )
        status = "none" if route is not None else "unavailable"
        return AnalysisDTO(status, None, None, None, (), None)


class RetryAnalysis:
    """Reopens a failed or skipped analysis - or starts one for a version that has none, published
    while no provider was configured. The caller schedules the run after responding."""

    def __init__(
        self,
        versions: VersionRepository,
        analyses: AnalysisRepository,
        resolve: ResolveModel,
        unit_of_work: UnitOfWork,
        tasks: TaskQueue,
    ) -> None:
        self._tasks = tasks
        self._versions = versions
        self._analyses = analyses
        self._resolve = resolve
        self._unit_of_work = unit_of_work

    async def execute(self, actor: Principal, version_id: VersionId) -> AnalysisDTO:
        found = await self._versions.get_with_playbook(version_id)
        if found is None:
            raise VersionNotFoundError
        version, playbook = found
        assert_can(actor, playbook.workspace_id, Permission.EDIT)
        route = await self._resolve.usable(
            playbook.workspace_id, Purpose.ANALYZE, platform_allowed=True
        )
        if route is None:
            return AnalysisDTO("unavailable", None, None, None, (), None)

        analysis = await self._analyses.get(version_id)
        if analysis is None:
            analysis = VersionAnalysis(version_id, AnalysisStatus.PENDING, key_of(version))
        elif analysis.status in {AnalysisStatus.FAILED, AnalysisStatus.SKIPPED}:
            analysis.reopen()
        else:
            raise AnalysisNotRetryableError
        await self._analyses.save(analysis)
        await schedule_analysis(self._tasks, version_id, playbook.workspace_id)
        await self._unit_of_work.commit()
        return _dto(analysis)


class AnalyzePending:
    """The sweep (V3): `python -m src.app.jobs analyze-pending`."""

    def __init__(self, analyses: AnalysisRepository, analyze: AnalyzeVersion) -> None:
        self._analyses = analyses
        self._analyze = analyze

    async def execute(self) -> int:
        due = await self._analyses.due(since=datetime.now(UTC) - SWEEP_AGE, limit=SWEEP_BATCH)
        for version_id in due:
            await self._analyze.execute(version_id)
        return len(due)
