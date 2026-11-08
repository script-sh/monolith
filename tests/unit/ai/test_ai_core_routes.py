from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pytest

from src.app.application.ai.errors import (
    AiProviderDisabledError,
    AiRateLimitedError,
    InsufficientFundsError,
    InvalidKeyError,
)
from src.app.application.ai.resolve import PlatformModel, ResolveModel
from src.app.application.common.ports.ai_models import ProviderError
from src.app.application.playbooks.services.gate import PublishGate
from src.app.application.playbooks.services.generation_quota import GenerationQuota
from src.app.application.playbooks.services.validate_throttle import ValidateThrottle
from src.app.application.playbooks.use_cases.explain_version import ExplainVersion
from src.app.application.playbooks.use_cases.generate_steps import GenerateSteps
from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
from src.app.core.errors.base import ForbiddenError
from src.app.domain.ai.providers import ProviderFailure, ProviderKind
from src.app.domain.playbooks.errors.generation_errors import (
    GenerationDisabledError,
    GenerationUnavailableError,
)
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.value_objects import Role, WorkspaceId
from tests._doubles import principal
from tests.ai_doubles import FixedAdapters, RouteNamedAdapters, StubRouting, assigned
from tests.unit.application.fakes import FakeCache, FakeRateLimiter, FakeUnitOfWork
from tests.unit.application.test_explain_version import (
    GOOD,
    VERSION_ID,
    ScriptedExplainer,
    StubVersions,
    version,
)
from tests.unit.application.test_generate_steps import (
    NGINX,
    FlaggingChecker,
    ScriptedGenerator,
    steps,
)

if TYPE_CHECKING:
    from src.app.application.common.ports.ai_models import AssignedModel
    from src.app.application.common.ports.script_explainer import (
        ExplanationAnswer,
        ExplanationRequest,
    )
    from src.app.application.common.ports.step_generator import (
        GenerationRequest,
        GeneratorAnswer,
    )

ACTOR = principal(UserId(7))
FAKE = PlatformModel(None, "fake")
OPENAI = PlatformModel(ProviderKind.OPENAI, "gpt-4o-mini")
OTHER_PROVIDER = uuid.UUID("99999999-bbbb-cccc-dddd-eeeeeeeeeeee")


class TransactionAwareGenerator(ScriptedGenerator):
    def __init__(self, unit_of_work: FakeUnitOfWork, *answers: GeneratorAnswer | Exception) -> None:
        super().__init__(*answers)
        self._unit_of_work = unit_of_work
        self.rollbacks_seen: list[int] = []

    async def generate(self, request: GenerationRequest) -> GeneratorAnswer:
        self.rollbacks_seen.append(self._unit_of_work.rollbacks)
        return await super().generate(request)


class TransactionAwareExplainer(ScriptedExplainer):
    def __init__(self, unit_of_work: FakeUnitOfWork, answer: ExplanationAnswer) -> None:
        super().__init__(answer)
        self._unit_of_work = unit_of_work
        self.rollbacks_seen: list[int] = []

    async def explain(self, request: ExplanationRequest) -> ExplanationAnswer:
        self.rollbacks_seen.append(self._unit_of_work.rollbacks)
        return await super().explain(request)


def generator_case(
    found: AssignedModel | None = None,
    *,
    platform: PlatformModel | None = FAKE,
    limiter: FakeRateLimiter | None = None,
    answers: tuple[GeneratorAnswer | Exception, ...] = (),
) -> tuple[GenerateSteps, TransactionAwareGenerator, FakeUnitOfWork, StubRouting]:
    unit_of_work, limiter = FakeUnitOfWork(), limiter or FakeRateLimiter()
    generator = TransactionAwareGenerator(unit_of_work, *(answers or (steps(NGINX),)))
    routing = StubRouting(found)
    use_case = GenerateSteps(
        ResolveModel(routing, platform=platform, fallback=True, providers_enabled=True),
        FixedAdapters(generator=generator),
        GenerationQuota(limiter, limit=5),
        ValidateSteps(
            PublishGate(FlaggingChecker()), ValidateThrottle(limiter, limit=1, window_seconds=60)
        ),
        unit_of_work,
    )
    return use_case, generator, unit_of_work, routing


async def draft(use_case: GenerateSteps, actor: Any = ACTOR, workspace: Any = None) -> Any:
    return await use_case.execute(
        actor, workspace, description="a web server", targets=("ubuntu",), steps=()
    )


async def test_the_personal_quota_is_spent_on_the_platform_route_and_only_there() -> None:
    platform_limiter, workspace_limiter = FakeRateLimiter(), FakeRateLimiter()
    on_platform, *_ = generator_case(limiter=platform_limiter)
    on_workspace, *_ = generator_case(assigned(), limiter=workspace_limiter)

    from_platform = await draft(on_platform)
    from_workspace = await draft(on_workspace)

    assert (from_platform.remaining, platform_limiter.hits) == (4, {"generate:user:7": 1})
    assert (from_workspace.remaining, workspace_limiter.hits) == (None, {})


async def test_the_request_transaction_is_over_before_the_first_model_call() -> None:
    use_case, generator, unit_of_work, _ = generator_case(
        answers=(steps(NGINX, {"module": "teleport"}), steps(NGINX))
    )

    await draft(use_case)

    assert generator.rollbacks_seen == [1, 1]
    assert unit_of_work.rollbacks == 1


async def test_a_viewer_does_not_spend_the_workspaces_money() -> None:
    organisation = uuid.uuid4()
    viewer = principal(UserId(7), **{str(organisation): Role.VIEWER})
    use_case, generator, _, routing = generator_case(assigned())

    with pytest.raises(ForbiddenError):
        await draft(use_case, viewer, WorkspaceId(organisation))

    assert generator.requests == []
    assert routing.asked == []


async def test_a_workspace_with_a_disabled_provider_is_refused_not_sent_to_the_platform() -> None:
    limiter = FakeRateLimiter()
    use_case, generator, _, _ = generator_case(
        assigned(disabled=True), platform=OPENAI, limiter=limiter
    )

    with pytest.raises(AiProviderDisabledError):
        await draft(use_case)

    assert generator.requests == []
    assert limiter.hits == {}


async def test_without_any_route_generation_is_disabled_and_costs_nothing() -> None:
    limiter = FakeRateLimiter()
    use_case, generator, _, _ = generator_case(platform=None, limiter=limiter)

    with pytest.raises(GenerationDisabledError):
        await draft(use_case)

    assert (generator.requests, limiter.hits) == ([], {})


@pytest.mark.parametrize(
    ("failure", "workspace_error"),
    [
        (ProviderError(ProviderFailure.INSUFFICIENT_FUNDS), InsufficientFundsError),
        (ProviderError(ProviderFailure.INVALID_KEY), InvalidKeyError),
        (ProviderError(ProviderFailure.RATE_LIMITED, 17), AiRateLimitedError),
        (ProviderError(ProviderFailure.PROVIDER_DOWN), GenerationUnavailableError),
    ],
)
async def test_a_workspace_is_told_why_its_provider_failed_and_the_platforms_account_is_not(
    failure: ProviderError, workspace_error: type[Exception]
) -> None:
    on_workspace, *_ = generator_case(assigned(), answers=(failure,))
    on_platform, *_ = generator_case(answers=(failure,))

    with pytest.raises(workspace_error) as refused:
        await draft(on_workspace)
    with pytest.raises(GenerationUnavailableError):
        await draft(on_platform)

    if isinstance(refused.value, AiRateLimitedError):
        assert refused.value.retry_after_seconds == 17


def explain_case(
    routing: StubRouting, cache: FakeCache, limiter: FakeRateLimiter | None = None
) -> tuple[ExplainVersion, TransactionAwareExplainer, FakeUnitOfWork]:
    unit_of_work = FakeUnitOfWork()
    explainer = TransactionAwareExplainer(unit_of_work, GOOD)
    use_case = ExplainVersion(
        StubVersions(version()),
        ResolveModel(routing, platform=OPENAI, fallback=True, providers_enabled=True),
        RouteNamedAdapters(explainer=explainer),
        GenerationQuota(limiter or FakeRateLimiter(), limit=5),
        cache,
        unit_of_work,
    )
    return use_case, explainer, unit_of_work


async def test_an_explanation_is_cached_per_provider_account_and_model() -> None:
    routing, cache = StubRouting(assigned(model="m1")), FakeCache()
    use_case, explainer, _ = explain_case(routing, cache)

    first = await use_case.execute(ACTOR, VERSION_ID)
    again = await use_case.execute(ACTOR, VERSION_ID)
    routing.found = assigned(model="m2")
    other_model = await use_case.execute(ACTOR, VERSION_ID)
    routing.found = assigned(model="m2", provider_id=OTHER_PROVIDER)
    other_account = await use_case.execute(ACTOR, VERSION_ID)

    assert [r.cached for r in (first, again, other_model, other_account)] == [
        False,
        True,
        False,
        False,
    ]
    assert len(explainer.requests) == 3


async def test_the_platform_route_still_reads_the_cache_written_before_this_release() -> None:
    cache = FakeCache()
    stored = '{"summary": "Old.", "steps": [], "cautions": []}'
    await cache.set(f"explain:openai:gpt-4o-mini:{version().id}", stored, 60)
    use_case, explainer, _ = explain_case(StubRouting(), cache)

    result = await use_case.execute(ACTOR, VERSION_ID)

    assert (result.cached, result.summary) == (True, "Old.")
    assert explainer.requests == []


async def test_explaining_spends_the_quota_only_on_a_platform_miss_and_ends_the_transaction() -> (
    None
):
    limiter = FakeRateLimiter()
    platform, platform_explainer, platform_uow = explain_case(StubRouting(), FakeCache(), limiter)
    workspace, workspace_explainer, _ = explain_case(
        StubRouting(assigned()), FakeCache(), limiter=limiter
    )

    on_platform = await platform.execute(ACTOR, VERSION_ID)
    hits_after_platform = dict(limiter.hits)
    on_workspace = await workspace.execute(ACTOR, VERSION_ID)

    assert (on_platform.remaining, on_workspace.remaining) == (4, None)
    assert hits_after_platform == limiter.hits == {"generate:user:7": 1}
    assert platform_explainer.rollbacks_seen == [1]
    assert workspace_explainer.rollbacks_seen == [1]
    assert platform_uow.rollbacks == 1
