from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from src.app.application.ai.resolve import PlatformModel
from src.app.application.common.ports.ai_models import Caller, ProviderError
from src.app.application.common.signals import CommitSignals
from src.app.application.playbooks.use_cases.analyze_version import AnalyzeVersion, GetAnalysis
from src.app.application.workspaces.notifications import Notifier
from src.app.domain.ai.providers import ProviderFailure, ProviderStatus
from src.app.domain.playbooks.value_objects.analysis import AnalysisStatus
from src.app.infrastructure.messaging.memory_event_bus import MemoryEventBus
from src.app.infrastructure.persistence.sqlalchemy.repositories.analysis_repository import (
    SqlAlchemyAnalysisRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.notification_repository import (
    SqlAlchemyNotificationRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.step_repository import (
    SqlAlchemyStepRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.version_repository import (
    SqlAlchemyVersionRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWork
from tests._doubles import principal
from tests.ai_doubles import RouteNamedAdapters, assigned, resolver
from tests.integration._playbook_factory import insert_user
from tests.integration.test_analyze_version import RISKY, ScriptedAnalyzer, publish, stored
from tests.unit.application.fakes import FakeRateLimiter

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.application.common.ports.ai_models import AssignedModel
    from src.app.domain.playbooks.value_objects.identifiers import VersionId
    from src.app.domain.users.value_objects.user_id import UserId

pytestmark = pytest.mark.integration

OTHER_ACCOUNT = uuid.UUID("99999999-bbbb-cccc-dddd-eeeeeeeeeeee")


def analyze_for(
    session: AsyncSession,
    analyzer: ScriptedAnalyzer,
    found: AssignedModel | None,
    limiter: FakeRateLimiter | None = None,
    adapters: RouteNamedAdapters | None = None,
) -> AnalyzeVersion:
    unit_of_work = SqlAlchemyUnitOfWork(session)
    return AnalyzeVersion(
        SqlAlchemyVersionRepository(session),
        SqlAlchemyStepRepository(session),
        SqlAlchemyAnalysisRepository(session),
        resolver(found, platform=PlatformModel(None, "fake")),
        adapters or RouteNamedAdapters(analyzer=analyzer),
        limiter or FakeRateLimiter(),
        unit_of_work,
        Notifier(
            SqlAlchemyNotificationRepository(session), CommitSignals(unit_of_work, MemoryEventBus())
        ),
        daily_limit=5,
    )


async def published(session: AsyncSession, email: str, name: str) -> tuple[UserId, VersionId]:
    owner = await insert_user(session, email, name)
    return owner, await publish(session, owner, name.title())


@pytest.mark.parametrize(
    "found",
    [
        assigned(status=ProviderStatus.UNFUNDED),
        assigned(status=ProviderStatus.INVALID),
        assigned(disabled=True),
    ],
)
async def test_a_provider_that_cannot_serve_leaves_the_analysis_skipped_and_uncalled(
    session: AsyncSession, found: AssignedModel
) -> None:
    _, version_id = await published(session, "a@example.com", "refused")
    analyzer = ScriptedAnalyzer(RISKY)

    await analyze_for(session, analyzer, found).execute(version_id)

    assert (await stored(session, version_id)).status is AnalysisStatus.SKIPPED
    assert analyzer.requests == []


@pytest.mark.parametrize(
    ("reason", "status", "attempts"),
    [
        (ProviderFailure.INSUFFICIENT_FUNDS, AnalysisStatus.SKIPPED, 0),
        (ProviderFailure.INVALID_KEY, AnalysisStatus.SKIPPED, 0),
        (ProviderFailure.RATE_LIMITED, AnalysisStatus.PENDING, 1),
        (ProviderFailure.PROVIDER_DOWN, AnalysisStatus.PENDING, 1),
    ],
)
async def test_the_reason_a_call_failed_decides_between_skipped_and_a_counted_retry(
    session: AsyncSession, reason: ProviderFailure, status: AnalysisStatus, attempts: int
) -> None:
    _, version_id = await published(session, "b@example.com", "failing")

    await analyze_for(session, ScriptedAnalyzer(ProviderError(reason)), assigned()).execute(
        version_id
    )

    result = await stored(session, version_id)
    assert (result.status, result.attempts) == (status, attempts)


async def test_the_authors_allowance_is_spent_on_the_platform_route_and_not_on_a_workspaces(
    session: AsyncSession,
) -> None:
    owner, version_id = await published(session, "c@example.com", "spender")
    _, other_version = await published(session, "d@example.com", "bystander")
    spent = FakeRateLimiter()
    spent.hits[f"analysis:user:{owner.value}"] = 5

    await analyze_for(session, ScriptedAnalyzer(RISKY), None, spent).execute(version_id)
    free = FakeRateLimiter()
    await analyze_for(session, ScriptedAnalyzer(RISKY), assigned(), free).execute(other_version)

    assert (await stored(session, version_id)).status is AnalysisStatus.SKIPPED
    assert (await stored(session, other_version)).status is AnalysisStatus.COMPLETED
    assert free.hits == {}


async def test_a_judgement_bought_with_one_account_is_not_handed_to_another(
    session: AsyncSession,
) -> None:
    owner = await insert_user(session, "e@example.com", "sharer")
    first = await publish(session, owner, "Same a")
    second = await publish(session, owner, "Same b")
    third = await publish(session, owner, "Same c")
    analyzer = ScriptedAnalyzer(RISKY)

    await analyze_for(session, analyzer, assigned()).execute(first)
    await analyze_for(session, analyzer, assigned(provider_id=OTHER_ACCOUNT)).execute(second)
    await analyze_for(session, analyzer, assigned()).execute(third)

    assert len(analyzer.requests) == 2
    assert (await stored(session, third)).analyzer == (await stored(session, first)).analyzer


async def test_the_api_answers_the_analyzer_without_the_account_and_never_raises_to_read(
    session: AsyncSession,
) -> None:
    owner, analysed = await published(session, "f@example.com", "reader")
    unanalysed = await publish(session, owner, "Waiting")
    await analyze_for(session, ScriptedAnalyzer(RISKY), assigned(model="m@2025")).execute(analysed)

    def reading(found: AssignedModel | None) -> GetAnalysis:
        return GetAnalysis(
            SqlAlchemyVersionRepository(session),
            SqlAlchemyAnalysisRepository(session),
            resolver(found),
        )

    shown = await reading(assigned()).execute(principal(owner), analysed)
    refused = await reading(assigned(status=ProviderStatus.UNFUNDED)).execute(
        principal(owner), unanalysed
    )
    open_route = await reading(None).execute(principal(owner), unanalysed)

    assert shown.analyzer == "openrouter:m@2025"
    assert (refused.status, open_route.status) == ("unavailable", "none")


async def test_the_workers_analysis_is_paid_for_by_the_workspace_and_asked_for_by_nobody(
    session: AsyncSession,
) -> None:
    _, version_id = await published(session, "e@example.com", "unasked")
    analyzer = ScriptedAnalyzer(RISKY)
    adapters = RouteNamedAdapters(analyzer=analyzer)

    await analyze_for(session, analyzer, assigned(), adapters=adapters).execute(version_id)

    assert adapters.callers == [Caller(user_id=None, operator_id=None)]
