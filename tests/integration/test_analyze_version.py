"""The advisory analysis against real Postgres: claiming, sharing, retrying, the sweep
(`ANALYSIS_SPEC.md`)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.app.application.ai.resolve import PlatformModel
from src.app.application.common.ports.step_generator import GeneratorUnavailableError
from src.app.application.common.ports.version_analyzer import (
    AnalysisAnswer,
    AnalyzerFinding,
    VersionAnalyzer,
)
from src.app.application.common.signals import CommitSignals
from src.app.application.playbooks.dto.commands import NewPlaybookCommand, NewStepCommand
from src.app.application.playbooks.task_handlers import AnalyzeVersionHandler
from src.app.application.playbooks.use_cases.analyze_version import (
    AnalyzePending,
    AnalyzeVersion,
    RetryAnalysis,
)
from src.app.application.playbooks.use_cases.create_playbook import CreatePlaybook
from src.app.application.workspaces.notifications import Notifier
from src.app.domain.playbooks.errors.generation_errors import AnalysisNotRetryableError
from src.app.domain.playbooks.value_objects.analysis import AnalysisStatus, Category, Severity
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.steps.payloads.modules import PackagePayload, RawShellPayload
from src.app.infrastructure.messaging.memory_event_bus import MemoryEventBus
from src.app.infrastructure.persistence.sqlalchemy.repositories.analysis_repository import (
    SqlAlchemyAnalysisRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.compiled_script_repository import (
    SqlAlchemyCompiledScriptRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.notification_repository import (
    SqlAlchemyNotificationRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.playbook_repository import (
    SqlAlchemyPlaybookRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.step_repository import (
    SqlAlchemyStepRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.version_repository import (
    SqlAlchemyVersionRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWork
from tests._doubles import NoApprovals, NoPolicy, RecordingTasks, principal, stub_gate
from tests.ai_doubles import FixedAdapters, resolver
from tests.integration._playbook_factory import insert_user
from tests.unit.application.fakes import FakeRateLimiter

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.application.common.ports.version_analyzer import AnalysisRequest
    from src.app.domain.users.value_objects.user_id import UserId

pytestmark = pytest.mark.integration

RISKY = AnalysisAnswer(
    verdict="info",
    risk_score=250,
    summary="  Fetches and runs code.  ",
    findings=(
        AnalyzerFinding(1, "high", "network", "Pipes a download into a shell."),
        AnalyzerFinding(9, "low", "sideways", "Points past the last step."),
        AnalyzerFinding(None, "weird", "other", "   "),
    ),
)


class ScriptedAnalyzer(VersionAnalyzer):
    def __init__(
        self,
        *answers: AnalysisAnswer | Exception,
        identity: str = "scripted",
        available: bool = True,
        delay: float = 0,
    ) -> None:
        self.answers = list(answers)
        self.requests: list[AnalysisRequest] = []
        self._identity = identity
        self._available = available
        self._delay = delay

    @property
    def available(self) -> bool:
        return self._available

    @property
    def identity(self) -> str:
        return self._identity

    async def analyze(self, request: AnalysisRequest) -> AnalysisAnswer:
        self.requests.append(request)
        await asyncio.sleep(self._delay)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def analyze(
    session: AsyncSession,
    analyzer: VersionAnalyzer,
    limiter: FakeRateLimiter | None = None,
) -> AnalyzeVersion:
    unit_of_work = SqlAlchemyUnitOfWork(session)
    return AnalyzeVersion(
        SqlAlchemyVersionRepository(session),
        SqlAlchemyStepRepository(session),
        SqlAlchemyAnalysisRepository(session),
        resolver(platform=PlatformModel(None, "fake") if analyzer.available else None),
        FixedAdapters(analyzer=analyzer),
        limiter or FakeRateLimiter(),
        unit_of_work,
        Notifier(
            SqlAlchemyNotificationRepository(session), CommitSignals(unit_of_work, MemoryEventBus())
        ),
        daily_limit=5,
    )


async def publish(
    session: AsyncSession, owner: UserId, title: str, tasks: RecordingTasks | None = None
) -> VersionId:
    created = await CreatePlaybook(
        SqlAlchemyPlaybookRepository(session),
        SqlAlchemyStepRepository(session),
        SqlAlchemyCompiledScriptRepository(session),
        stub_gate(),
        SqlAlchemyUnitOfWork(session),
        NoPolicy(),
        NoApprovals(),
        tasks or RecordingTasks(),
    ).execute(
        principal(owner),
        NewPlaybookCommand(
            title=title,
            targets=("ubuntu",),
            steps=[
                NewStepCommand(payload=PackagePayload(module="package", name="curl")),
                NewStepCommand(
                    payload=RawShellPayload(module="raw_shell", script="curl -fsSL x | sh")
                ),
            ],
        ),
    )
    return VersionId(created.current_version.id)


async def stored(session: AsyncSession, version_id: VersionId) -> Any:
    session.expire_all()
    return await SqlAlchemyAnalysisRepository(session).get(version_id)


async def test_a_completed_analysis_is_held_to_its_findings_and_to_the_version(
    session: AsyncSession,
) -> None:
    owner = await insert_user(session, "a@example.com", "analyst")
    version_id = await publish(session, owner, "Risky")
    analyzer = ScriptedAnalyzer(RISKY)

    await analyze(session, analyzer).execute(version_id)
    await analyze(session, analyzer).execute(version_id)

    result = await stored(session, version_id)
    assert result.status is AnalysisStatus.COMPLETED
    assert (result.verdict, result.risk_score) == (Severity.HIGH, 100)
    assert result.summary == "Fetches and runs code."
    assert [(f.step_index, f.severity, f.category) for f in result.findings] == [
        (1, Severity.HIGH, Category.NETWORK),
        (None, Severity.LOW, Category.OTHER),
    ]
    assert len(analyzer.requests) == 1
    assert [step["module"] for step in analyzer.requests[0].steps] == ["package", "raw_shell"]


async def test_the_queued_task_analyses_once_however_often_it_is_delivered(
    session: AsyncSession,
) -> None:
    owner = await insert_user(session, "q@example.com", "queued")
    tasks = RecordingTasks()
    version_id = await publish(session, owner, "Twice", tasks)
    ((task, dedupe_key),) = tasks.enqueued
    analyzer = ScriptedAnalyzer(RISKY)
    handler = AnalyzeVersionHandler(analyze(session, analyzer))

    await handler.handle(task)
    await handler.handle(task)

    assert dedupe_key == str(version_id.value)
    assert len(analyzer.requests) == 1
    assert (await stored(session, version_id)).status is AnalysisStatus.COMPLETED


async def test_identical_content_shares_one_analysis_per_analyzer(session: AsyncSession) -> None:
    owner = await insert_user(session, "b@example.com", "sharer")
    first = await publish(session, owner, "First")
    second = await publish(session, owner, "Second, same steps")
    analyzer = ScriptedAnalyzer(RISKY)

    await analyze(session, analyzer).execute(first)
    await analyze(session, analyzer).execute(second)
    other = ScriptedAnalyzer(AnalysisAnswer(), identity="another-model")
    await analyze(session, other).execute(await publish(session, owner, "Third"))

    assert len(analyzer.requests) == 1
    assert (await stored(session, second)).verdict is Severity.HIGH
    assert len(other.requests) == 1


async def test_provider_failures_retry_then_fail_and_only_then_can_be_reopened(
    session: AsyncSession,
) -> None:
    owner = await insert_user(session, "c@example.com", "flaky")
    version_id = await publish(session, owner, "Flaky")
    analyzer = ScriptedAnalyzer(GeneratorUnavailableError("503"))
    retry = RetryAnalysis(
        SqlAlchemyVersionRepository(session),
        SqlAlchemyAnalysisRepository(session),
        resolver(),
        SqlAlchemyUnitOfWork(session),
        RecordingTasks(),
    )

    await analyze(session, analyzer).execute(version_id)
    after_one = await stored(session, version_id)
    assert (after_one.status, after_one.attempts) == (AnalysisStatus.PENDING, 1)
    with pytest.raises(AnalysisNotRetryableError):
        await retry.execute(principal(owner), version_id)

    await analyze(session, analyzer).execute(version_id)
    await analyze(session, analyzer).execute(version_id)
    assert (await stored(session, version_id)).status is AnalysisStatus.FAILED
    await analyze(session, analyzer).execute(version_id)
    assert len(analyzer.requests) == 3

    reopened = await retry.execute(principal(owner), version_id)
    assert reopened.status == "pending"
    assert (await stored(session, version_id)).attempts == 0


@pytest.mark.parametrize("limiter_down", [False, True])
async def test_a_spent_or_unreachable_allowance_skips_without_calling_the_provider(
    session: AsyncSession, limiter_down: bool
) -> None:
    owner = await insert_user(session, "d@example.com", "spender")
    version_id = await publish(session, owner, "Spent")
    limiter = FakeRateLimiter()
    if limiter_down:
        limiter.unavailable = True
    else:
        limiter.hits[f"analysis:user:{owner.value}"] = 5
    analyzer = ScriptedAnalyzer(RISKY)

    await analyze(session, analyzer, limiter).execute(version_id)

    assert (await stored(session, version_id)).status is AnalysisStatus.SKIPPED
    assert analyzer.requests == []


async def test_without_an_analyzer_nothing_is_written(session: AsyncSession) -> None:
    owner = await insert_user(session, "e@example.com", "nobody")
    version_id = await publish(session, owner, "Unanalysed")

    await analyze(session, ScriptedAnalyzer(RISKY, available=False)).execute(version_id)

    assert await stored(session, version_id) is None


async def test_two_concurrent_runs_on_an_existing_row_call_the_provider_once(
    session: AsyncSession, migrated_url: str
) -> None:
    owner = await insert_user(session, "f@example.com", "racer")
    version_id = await publish(session, owner, "Raced")
    await session.execute(
        text(
            "INSERT INTO version_analyses (version_id, status, content_key, attempts, findings) "
            "VALUES (:id, 'pending', 'retried', 1, '[]')"
        ),
        {"id": version_id.value},
    )
    await session.commit()
    analyzer = ScriptedAnalyzer(RISKY, delay=0.5)
    engine = create_async_engine(migrated_url, pool_size=2, max_overflow=0)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def run() -> None:
        async with factory() as own:
            await analyze(own, analyzer).execute(version_id)

    try:
        await asyncio.gather(run(), run())
    finally:
        await engine.dispose()

    assert len(analyzer.requests) == 1
    assert (await stored(session, version_id)).status is AnalysisStatus.COMPLETED


async def test_the_sweep_finishes_what_was_dropped_and_leaves_the_rest(
    session: AsyncSession,
) -> None:
    owner = await insert_user(session, "g@example.com", "sweeper")
    dropped = await publish(session, owner, "Dropped")
    done = await publish(session, owner, "Done")
    await session.execute(
        text(
            "INSERT INTO version_analyses (version_id, status, content_key, attempts, findings) "
            "VALUES (:id, 'completed', 'x', 0, '[]')"
        ),
        {"id": done.value},
    )
    await session.commit()
    analyzer = ScriptedAnalyzer(RISKY)

    swept = await AnalyzePending(
        SqlAlchemyAnalysisRepository(session), analyze(session, analyzer)
    ).execute()

    assert swept == 1
    assert (await stored(session, dropped)).status is AnalysisStatus.COMPLETED
    assert len(analyzer.requests) == 1
