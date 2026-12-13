from __future__ import annotations

import dataclasses
import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from pydantic import Field

from src.app.application.ai.resolve import PlatformModel, ResolveModel
from src.app.application.common.ports.ai_ledger import AiLedger, Reservation, UsageEntry
from src.app.application.common.ports.ai_models import (
    AiAdapters,
    AiRouting,
    AssignedChatModel,
    AssignedModel,
    Route,
    RouteSource,
)
from src.app.application.common.ports.script_explainer import ScriptExplainer
from src.app.application.common.ports.secret_box import NoSecretBox
from src.app.application.common.ports.version_analyzer import VersionAnalyzer
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.chat_models import ChatModelListing, ModelRef, platform_entry
from src.app.domain.ai.providers import ProviderKind, ProviderStatus
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.ai.balance import OpenRouterBalance
from src.app.infrastructure.ai.clients import Transport
from src.app.infrastructure.ai.model_clients import ModelClients, PlatformEndpoint
from tests.unit.application.fakes import FakeCache

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from decimal import Decimal

    from src.app.application.common.ports.ai_models import Caller
    from src.app.application.common.ports.script_explainer import (
        ExplanationAnswer,
        ExplanationRequest,
    )
    from src.app.application.common.ports.step_generator import StepGenerator
    from src.app.application.common.ports.version_analyzer import AnalysisAnswer, AnalysisRequest
    from src.app.domain.ai.providers import ProviderFailure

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

    async def chat_model(
        self, workspace_id: WorkspaceId, ref: ModelRef | None
    ) -> AssignedChatModel | None:
        self.asked.append((workspace_id, Purpose.AGENT))
        found = self.found
        entry = platform_entry(workspace_id, datetime(2026, 1, 1, tzinfo=UTC), is_default=True)
        if found is not None:
            entry = dataclasses.replace(
                entry,
                ref=ModelRef(found.provider_id, found.model),
                max_output_tokens=found.max_output_tokens,
                input_usd_per_mtok=found.input_usd_per_mtok,
                output_usd_per_mtok=found.output_usd_per_mtok,
                tool_calling_confirmed=True,
            )
        listing = ChatModelListing(
            entry=entry,
            provider_name=None if found is None else found.provider_name,
            provider_kind=None if found is None else found.kind,
            provider_usable=True,
            catalog=None,
            missing_since=None,
            catalog_complete=False,
        )
        return AssignedChatModel(listing, found, has_budget=False)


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


class RecordingLedger(AiLedger):
    def __init__(
        self,
        reservation: Reservation | None = None,
        *,
        refusal: Exception | None = None,
        settle_failure: BaseException | None = None,
        converted: bool = False,
    ) -> None:
        self.reservation = reservation
        self.refusal = refusal
        self.settle_failure = settle_failure
        self.converted = converted
        self.reserved: list[tuple[Route, Caller, int]] = []
        self.reserved_amounts: list[tuple[Route, Caller, Decimal | None]] = []
        self.settled: list[tuple[UsageEntry, uuid.UUID | None]] = []
        self.failed: list[tuple[uuid.UUID, ProviderFailure]] = []
        self.succeeded: list[uuid.UUID] = []

    async def reserve(self, route: Route, caller: Caller, prompt_chars: int) -> Reservation | None:
        self.reserved.append((route, caller, prompt_chars))
        if self.refusal is not None:
            raise self.refusal
        return self.reservation

    async def reserve_amount(
        self, route: Route, caller: Caller, amount_usd: Decimal | None
    ) -> Reservation | None:
        self.reserved_amounts.append((route, caller, amount_usd))
        if self.refusal is not None:
            raise self.refusal
        return self.reservation

    async def settle(self, entry: UsageEntry, reservation_id: uuid.UUID | None) -> bool:
        if self.settle_failure is not None:
            raise self.settle_failure
        if self.converted:
            return False
        self.settled.append((entry, reservation_id))
        return True

    async def provider_failed(self, provider_id: uuid.UUID, failure: ProviderFailure) -> None:
        self.failed.append((provider_id, failure))

    async def provider_succeeded(self, provider_id: uuid.UUID) -> None:
        self.succeeded.append(provider_id)


def metered(transport: Transport) -> tuple[AiLedger, OpenRouterBalance]:
    return RecordingLedger(), OpenRouterBalance(FakeCache(), transport)


def platform_clients(
    base_url: str,
    key: str,
    *,
    timeout_seconds: float = 5,
    ledger: AiLedger | None = None,
) -> ModelClients:
    async def nothing(workspace_id: WorkspaceId, provider_id: uuid.UUID) -> None:
        return None

    transport = Transport(allow_private=False)
    return ModelClients(
        nothing,
        NoSecretBox(),
        transport,
        PlatformEndpoint(base_url, key),
        ledger or RecordingLedger(),
        OpenRouterBalance(FakeCache(), transport),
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


class FakeChat(BaseChatModel):
    reply: dict[str, Any] = Field(default_factory=dict)
    failure: Exception | None = None
    cost: float = 0.01
    during: Any = None

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _generate(self, *_: Any, **__: Any) -> ChatResult:
        raise NotImplementedError

    def bind_tools(self, *_: Any, **__: Any) -> Any:
        return self

    async def _agenerate(self, *_: Any, **__: Any) -> ChatResult:
        if self.during is not None:
            await self.during()
        if self.failure is not None:
            raise self.failure
        usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
        message = AIMessage(
            content=json.dumps(self.reply),
            usage_metadata=usage,
            response_metadata={"token_usage": {"cost": self.cost}},
        )
        return ChatResult(
            generations=[ChatGeneration(message=message)],
            llm_output={"token_usage": {"cost": self.cost}},
        )

    def with_structured_output(self, schema: Any, **_: Any) -> Any:
        async def run(messages: Any) -> dict[str, Any]:
            raw = await self.ainvoke(messages)
            return {"raw": raw, "parsed": json.loads(str(raw.content))}

        return RunnableLambda(run)


def fake_chat_model(
    reply: dict[str, Any], failure: Exception | None = None, during: Any = None
) -> Any:
    @asynccontextmanager
    async def chat_model(
        spec: Any, transport: Any, *, callbacks: Any = None, **_: Any
    ) -> AsyncIterator[BaseChatModel]:
        yield FakeChat(reply=reply, failure=failure, callbacks=callbacks, during=during)

    return chat_model
