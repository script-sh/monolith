from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from src.app.application.ai.resolve import PlatformModel, ResolveModel
from src.app.application.common.ports.ai_models import (
    AiAdapters,
    AiRouting,
    AssignedModel,
    Route,
    RouteSource,
)
from src.app.application.common.ports.script_explainer import ScriptExplainer
from src.app.application.common.ports.secret_box import NoSecretBox
from src.app.application.common.ports.version_analyzer import VersionAnalyzer
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import ProviderKind, ProviderStatus
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.ai.clients import Transport
from src.app.infrastructure.ai.model_clients import ModelClients, PlatformEndpoint

if TYPE_CHECKING:
    from src.app.application.common.ports.ai_models import Caller
    from src.app.application.common.ports.script_explainer import (
        ExplanationAnswer,
        ExplanationRequest,
    )
    from src.app.application.common.ports.step_generator import StepGenerator
    from src.app.application.common.ports.version_analyzer import AnalysisAnswer, AnalysisRequest

PROVIDER_ID = uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")


def assigned(
    *,
    kind: ProviderKind = ProviderKind.OPENROUTER,
    status: ProviderStatus = ProviderStatus.OK,
    disabled: bool = False,
    model: str = "vendor/model",
    provider_id: uuid.UUID = PROVIDER_ID,
) -> AssignedModel:
    return AssignedModel(
        provider_id=provider_id,
        provider_name="Mine",
        kind=kind,
        status=status,
        disabled=disabled,
        model=model,
        max_output_tokens=2048,
    )


class StubRouting(AiRouting):
    def __init__(self, found: AssignedModel | None = None) -> None:
        self.found = found
        self.asked: list[tuple[WorkspaceId, Purpose]] = []

    async def assignment(self, workspace_id: WorkspaceId, purpose: Purpose) -> AssignedModel | None:
        self.asked.append((workspace_id, purpose))
        return self.found


def resolver(
    found: AssignedModel | None = None,
    *,
    platform: PlatformModel | None = PlatformModel(None, "fake"),
    fallback: bool = True,
    providers_enabled: bool = True,
) -> ResolveModel:
    return ResolveModel(
        StubRouting(found),
        platform=platform,
        fallback=fallback,
        providers_enabled=providers_enabled,
    )


class FixedAdapters(AiAdapters):
    def __init__(
        self,
        *,
        generator: StepGenerator | None = None,
        explainer: ScriptExplainer | None = None,
        analyzer: VersionAnalyzer | None = None,
    ) -> None:
        self._generator = generator
        self._explainer = explainer
        self._analyzer = analyzer
        self.routes: list[Route] = []
        self.callers: list[Caller] = []

    def generator(self, route: Route, caller: Caller) -> StepGenerator:
        self._seen(route, caller)
        assert self._generator is not None
        return self._generator

    def explainer(self, route: Route, caller: Caller) -> ScriptExplainer:
        self._seen(route, caller)
        assert self._explainer is not None
        return self._explainer

    def analyzer(self, route: Route, caller: Caller) -> VersionAnalyzer:
        self._seen(route, caller)
        assert self._analyzer is not None
        return self._analyzer

    def _seen(self, route: Route, caller: Caller) -> None:
        self.routes.append(route)
        self.callers.append(caller)


WORKSPACE = WorkspaceId(uuid.UUID("11111111-2222-3333-4444-555555555555"))


def platform_route(
    purpose: Purpose = Purpose.GENERATE, model: str = "gpt-4o-mini", max_output_tokens: int = 4096
) -> Route:
    return Route(
        source=RouteSource.PLATFORM,
        workspace_id=WORKSPACE,
        purpose=purpose,
        kind=ProviderKind.OPENAI,
        model=model,
        max_output_tokens=max_output_tokens,
        identity=f"openai:{model}",
    )


def platform_clients(base_url: str, key: str, *, timeout_seconds: float = 5) -> ModelClients:
    async def nothing(workspace_id: WorkspaceId, provider_id: uuid.UUID) -> None:
        return None

    return ModelClients(
        nothing,
        NoSecretBox(),
        Transport(allow_private=False),
        PlatformEndpoint(base_url, key),
        timeout_seconds=timeout_seconds,
    )


class RenamedExplainer(ScriptExplainer):
    def __init__(self, inner: ScriptExplainer, identity: str) -> None:
        self._inner = inner
        self._identity = identity

    @property
    def available(self) -> bool:
        return True

    @property
    def identity(self) -> str:
        return self._identity

    async def explain(self, request: ExplanationRequest) -> ExplanationAnswer:
        return await self._inner.explain(request)


class RenamedAnalyzer(VersionAnalyzer):
    def __init__(self, inner: VersionAnalyzer, identity: str) -> None:
        self._inner = inner
        self._identity = identity

    @property
    def available(self) -> bool:
        return True

    @property
    def identity(self) -> str:
        return self._identity

    async def analyze(self, request: AnalysisRequest) -> AnalysisAnswer:
        return await self._inner.analyze(request)


class RouteNamedAdapters(FixedAdapters):
    def explainer(self, route: Route, caller: Caller) -> ScriptExplainer:
        return RenamedExplainer(super().explainer(route, caller), route.identity)

    def analyzer(self, route: Route, caller: Caller) -> VersionAnalyzer:
        return RenamedAnalyzer(super().analyzer(route, caller), route.identity)
