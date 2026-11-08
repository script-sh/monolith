"""What a published version will do, in words, for its owner (`EXPLAIN_SPEC.md`).

Advisory and never stored in the database: a version is immutable, so its explanation is cached
by version and provider, and a repeat request costs nothing.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Final

from src.app.application.ai.errors import refusal_for
from src.app.application.common.ports.ai_models import Caller, ProviderError, RouteSource
from src.app.application.common.ports.cache import CacheUnavailableError
from src.app.application.common.ports.script_explainer import (
    ExplanationRequest,
    StepExplanation,
)
from src.app.application.common.ports.step_generator import GeneratorUnavailableError
from src.app.core.logging.logger import get_logger
from src.app.domain.ai.assignments import Purpose
from src.app.domain.playbooks.errors.generation_errors import (
    ExplanationRefusedError,
    GenerationDisabledError,
    GenerationUnavailableError,
)
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.application.ai.resolve import ResolveModel
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.ai_models import AiAdapters
    from src.app.application.common.ports.cache import Cache
    from src.app.application.common.ports.script_explainer import ExplanationAnswer
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.dto.playbook_dto import VersionDTO
    from src.app.application.playbooks.services.generation_quota import GenerationQuota
    from src.app.application.playbooks.use_cases.read_playbooks import GetVersion
    from src.app.domain.playbooks.value_objects.identifiers import VersionId
    from src.app.domain.workspaces.value_objects import WorkspaceId

logger = get_logger(__name__)

CACHE_TTL_SECONDS: Final = 30 * 86_400
MAX_SUMMARY: Final = 1000
MAX_STEP_TEXT: Final = 600
MAX_CAUTIONS: Final = 10
MAX_CAUTION: Final = 300
MAX_REFUSAL: Final = 500


@dataclass(frozen=True, slots=True)
class ExplanationDTO:
    summary: str
    steps: tuple[StepExplanation, ...]
    cautions: tuple[str, ...]
    cached: bool
    remaining: int | None


class ExplainVersion:
    def __init__(
        self,
        version: GetVersion,
        resolve: ResolveModel,
        adapters: AiAdapters,
        quota: GenerationQuota,
        cache: Cache,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._version = version
        self._resolve = resolve
        self._adapters = adapters
        self._quota = quota
        self._cache = cache
        self._unit_of_work = unit_of_work

    async def execute(self, actor: Principal, version_id: VersionId) -> ExplanationDTO:
        version, workspace_id = await self._version.scoped(actor, version_id)
        return await self.explain(
            version, workspace_id, Caller(user_id=actor.user_id.value), platform_allowed=True
        )

    async def explain(
        self,
        version: VersionDTO,
        workspace_id: WorkspaceId,
        requester: Caller,
        *,
        platform_allowed: bool,
    ) -> ExplanationDTO:
        route = await self._resolve.resolve(
            workspace_id, Purpose.EXPLAIN, platform_allowed=platform_allowed
        )
        if route is None:
            raise GenerationDisabledError
        explainer = self._adapters.explainer(route, requester)

        key = f"explain:{explainer.identity}:{version.id}"
        cached = await self._cached(key)
        if cached is not None:
            return cached

        remaining = None
        if route.source is RouteSource.PLATFORM:
            if requester.user_id is None:
                raise GenerationDisabledError
            remaining = await self._quota.consume(UserId(requester.user_id))
        await self._unit_of_work.rollback()
        try:
            answer = await explainer.explain(
                ExplanationRequest(
                    targets=tuple(version.targets),
                    context=dict(version.context),
                    steps=tuple(dict(step.payload) for step in version.steps),
                )
            )
        except ProviderError as failure:
            logger.warning("Script explainer failed: %s", failure)
            raise refusal_for(failure, route) from failure
        except GeneratorUnavailableError as failure:
            logger.warning("Script explainer failed: %s", failure)
            raise GenerationUnavailableError from failure
        if answer.refusal is not None:
            raise ExplanationRefusedError(answer.refusal.strip()[:MAX_REFUSAL])

        explained = _held_to_version(answer, step_count=len(version.steps))
        if not explained.summary and not explained.steps:
            logger.warning("Script explainer answered with nothing usable")
            raise GenerationUnavailableError
        await self._store(key, explained)
        return ExplanationDTO(
            summary=explained.summary,
            steps=explained.steps,
            cautions=explained.cautions,
            cached=False,
            remaining=remaining,
        )

    async def _cached(self, key: str) -> ExplanationDTO | None:
        try:
            stored = await self._cache.get(key)
        except CacheUnavailableError:
            return None
        if stored is None:
            return None
        document = json.loads(stored)
        return ExplanationDTO(
            summary=document["summary"],
            steps=tuple(StepExplanation(**step) for step in document["steps"]),
            cautions=tuple(document["cautions"]),
            cached=True,
            remaining=None,
        )

    async def _store(self, key: str, explained: _Explained) -> None:
        try:
            await self._cache.set(key, json.dumps(asdict(explained)), CACHE_TTL_SECONDS)
        except CacheUnavailableError:
            logger.warning("Cache unavailable; explanation not cached")


@dataclass(frozen=True, slots=True)
class _Explained:
    summary: str
    steps: tuple[StepExplanation, ...]
    cautions: tuple[str, ...]


def _held_to_version(answer: ExplanationAnswer, *, step_count: int) -> _Explained:
    seen: set[int] = set()
    steps: list[StepExplanation] = []
    for step in answer.steps:
        text = step.text.strip()
        if not 0 <= step.index < step_count or step.index in seen or not text:
            continue
        seen.add(step.index)
        steps.append(StepExplanation(step.index, text[:MAX_STEP_TEXT]))
    cautions = [caution.strip()[:MAX_CAUTION] for caution in answer.cautions if caution.strip()]
    return _Explained(
        summary=answer.summary.strip()[:MAX_SUMMARY],
        steps=tuple(sorted(steps, key=lambda step: step.index)),
        cautions=tuple(cautions[:MAX_CAUTIONS]),
    )
