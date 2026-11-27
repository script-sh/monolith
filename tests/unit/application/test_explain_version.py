"""Explaining a version: cache, quota and holding the answer to the version (`EXPLAIN_SPEC.md`)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from src.app.application.ai.resolve import PlatformModel
from src.app.application.common.ports.script_explainer import (
    ExplanationAnswer,
    ScriptExplainer,
    StepExplanation,
)
from src.app.application.common.ports.step_generator import GeneratorUnavailableError
from src.app.application.playbooks.dto.playbook_dto import PullsDTO, StepDTO, VersionDTO
from src.app.application.playbooks.services.generation_quota import GenerationQuota
from src.app.application.playbooks.use_cases.explain_version import (
    MAX_STEP_TEXT,
    ExplainVersion,
)
from src.app.application.playbooks.use_cases.read_playbooks import GetVersion
from src.app.core.errors.base import ForbiddenError
from src.app.domain.playbooks.errors.generation_errors import (
    ExplanationRefusedError,
    GenerationDisabledError,
    GenerationUnavailableError,
)
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.users.value_objects.user_id import UserId
from tests._doubles import personal_workspace, principal
from tests.ai_doubles import FixedAdapters, resolver
from tests.unit.application.fakes import FakeCache, FakeRateLimiter, FakeUnitOfWork

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.script_explainer import ExplanationRequest
    from src.app.domain.workspaces.value_objects import WorkspaceId

ACTOR = principal(UserId(7))
VERSION_ID = VersionId(uuid.UUID("11111111-2222-3333-4444-555555555555"))
QUOTA_KEY = "generate:user:7"


def version(step_count: int = 2) -> VersionDTO:
    return VersionDTO(
        id=VERSION_ID.value,
        short_id="Ab3dE6gH",
        playbook_id=uuid.uuid4(),
        version_number=1,
        targets=("ubuntu",),
        context={},
        revoked_at=None,
        restored_from_version_id=None,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        pullable=True,
        pulls=PullsDTO.never(),
        required_variables=(),
        steps=tuple(
            StepDTO(
                index=i,
                hash_id="0" * 64,
                payload={"module": "package", "name": f"p{i}"},
                context={},
            )
            for i in range(step_count)
        ),
    )


class StubVersions(GetVersion):
    def __init__(self, found: VersionDTO | Exception) -> None:
        self.found = found

    async def scoped(
        self, actor: Principal, version_id: VersionId
    ) -> tuple[VersionDTO, WorkspaceId]:
        if isinstance(self.found, Exception):
            raise self.found
        return self.found, personal_workspace(actor.user_id)


class ScriptedExplainer(ScriptExplainer):
    def __init__(
        self,
        answer: ExplanationAnswer | Exception,
        *,
        identity: str = "fake",
        available: bool = True,
    ) -> None:
        self.answer = answer
        self.requests: list[ExplanationRequest] = []
        self._identity = identity
        self._available = available

    @property
    def available(self) -> bool:
        return self._available

    @property
    def identity(self) -> str:
        return self._identity

    async def explain(self, request: ExplanationRequest) -> ExplanationAnswer:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


GOOD = ExplanationAnswer(
    summary="Two packages.",
    steps=(StepExplanation(0, "First."), StepExplanation(1, "Second.")),
    cautions=("Careful.",),
)


def use_case(
    explainer: ScriptExplainer,
    *,
    cache: FakeCache | None = None,
    limiter: FakeRateLimiter | None = None,
    found: VersionDTO | Exception | None = None,
) -> ExplainVersion:
    return ExplainVersion(
        StubVersions(found if found is not None else version()),
        resolver(platform=PlatformModel(None, "fake") if explainer.available else None),
        FixedAdapters(explainer=explainer),
        GenerationQuota(limiter or FakeRateLimiter(), limit=5),
        cache or FakeCache(),
        FakeUnitOfWork(),
    )


async def test_a_repeat_comes_from_the_cache_without_quota_or_provider() -> None:
    cache, limiter = FakeCache(), FakeRateLimiter()
    explainer = ScriptedExplainer(GOOD)
    explain = use_case(explainer, cache=cache, limiter=limiter)

    first = await explain.execute(ACTOR, VERSION_ID)
    second = await explain.execute(ACTOR, VERSION_ID)

    assert (first.cached, first.remaining) == (False, 4)
    assert (second.cached, second.remaining) == (True, None)
    assert (second.summary, second.steps, second.cautions) == (
        first.summary,
        first.steps,
        first.cautions,
    )
    assert len(explainer.requests) == 1
    assert limiter.hits == {QUOTA_KEY: 1}


async def test_another_provider_does_not_read_the_first_ones_cache() -> None:
    cache = FakeCache()
    await use_case(ScriptedExplainer(GOOD, identity="fake"), cache=cache).execute(ACTOR, VERSION_ID)
    model = ScriptedExplainer(GOOD, identity="openai:gpt-4o-mini")

    result = await use_case(model, cache=cache).execute(ACTOR, VERSION_ID)

    assert not result.cached
    assert len(model.requests) == 1


async def test_the_answer_is_held_to_the_version() -> None:
    answer = ExplanationAnswer(
        summary="  S  ",
        steps=(
            StepExplanation(1, "kept second"),
            StepExplanation(1, "a repeat"),
            StepExplanation(2, "past the end"),
            StepExplanation(-1, "before the start"),
            StepExplanation(0, "x" * (MAX_STEP_TEXT + 50)),
        ),
        cautions=(" ", "c", *(f"c{i}" for i in range(20))),
    )

    result = await use_case(ScriptedExplainer(answer)).execute(ACTOR, VERSION_ID)

    assert result.summary == "S"
    assert [(s.index, len(s.text)) for s in result.steps] == [(0, MAX_STEP_TEXT), (1, 11)]
    assert result.cautions[0] == "c"
    assert len(result.cautions) == 10


async def test_an_empty_answer_is_the_providers_failure_and_is_not_cached() -> None:
    cache = FakeCache()

    with pytest.raises(GenerationUnavailableError):
        await use_case(ScriptedExplainer(ExplanationAnswer()), cache=cache).execute(
            ACTOR, VERSION_ID
        )

    assert cache.values == {}


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (ExplanationAnswer(refusal=" No. "), ExplanationRefusedError),
        (GeneratorUnavailableError("500"), GenerationUnavailableError),
    ],
)
async def test_refusals_and_failures_map_to_their_errors(
    answer: ExplanationAnswer | Exception, error: type[Exception]
) -> None:
    with pytest.raises(error):
        await use_case(ScriptedExplainer(answer)).execute(ACTOR, VERSION_ID)


async def test_a_broken_cache_is_a_miss_not_an_error() -> None:
    cache = FakeCache()
    cache.unavailable = True

    result = await use_case(ScriptedExplainer(GOOD), cache=cache).execute(ACTOR, VERSION_ID)

    assert result.summary == "Two packages."


async def test_access_is_checked_before_anything_else_costs() -> None:
    limiter = FakeRateLimiter()
    explainer = ScriptedExplainer(GOOD, available=False)

    with pytest.raises(ForbiddenError):
        await use_case(explainer, limiter=limiter, found=ForbiddenError("not yours")).execute(
            ACTOR, VERSION_ID
        )
    with pytest.raises(GenerationDisabledError):
        await use_case(explainer, limiter=limiter).execute(ACTOR, VERSION_ID)

    assert limiter.hits == {}


async def test_the_provider_sees_every_step_in_order() -> None:
    explainer = ScriptedExplainer(GOOD)

    await use_case(explainer, found=version(3)).execute(ACTOR, VERSION_ID)

    request: Any = explainer.requests[0]
    assert [step["name"] for step in request.steps] == ["p0", "p1", "p2"]
    assert request.targets == ("ubuntu",)
