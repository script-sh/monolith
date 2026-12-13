from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from src.app.application.common.ports.step_generator import GeneratorUnavailableError

if TYPE_CHECKING:
    import uuid
    from decimal import Decimal

    from src.app.application.common.ports.script_explainer import ScriptExplainer
    from src.app.application.common.ports.step_generator import StepGenerator
    from src.app.application.common.ports.version_analyzer import VersionAnalyzer
    from src.app.domain.ai.assignments import Purpose
    from src.app.domain.ai.catalog import EffortStyle, Listing
    from src.app.domain.ai.chat_models import ChatModelListing, Effort, ModelRef
    from src.app.domain.ai.providers import ProviderFailure, ProviderKind, ProviderStatus
    from src.app.domain.workspaces.value_objects import WorkspaceId


class ProviderError(GeneratorUnavailableError):
    def __init__(self, reason: ProviderFailure, retry_after: int | None = None) -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.retry_after = retry_after


class ProbeOutcome(StrEnum):
    OK = "ok"
    INSUFFICIENT_FUNDS = "insufficient_funds"
    INVALID_KEY = "invalid_key"
    RATE_LIMITED = "rate_limited"
    PROVIDER_DOWN = "provider_down"
    MODEL_REJECTED = "model_rejected"
    NO_STRUCTURED_OUTPUT = "no_structured_output"
    NO_TOOL_CALLS = "no_tool_calls"
    EFFORT_REJECTED = "effort_rejected"


@dataclass(frozen=True, slots=True)
class ProbeTarget:
    kind: ProviderKind
    endpoint: str
    pinned: bool
    model: str
    max_output_tokens: int


@dataclass(frozen=True, slots=True)
class ProbeResult:
    outcome: ProbeOutcome
    latency_ms: int
    reply: str | None
    cost_usd: Decimal | None
    balance_usd: Decimal | None
    input_tokens: int | None = None
    output_tokens: int | None = None
    audio_ms: int | None = None


class ProviderProbe(ABC):
    @abstractmethod
    async def probe(self, target: ProbeTarget, key: str) -> ProbeResult: ...

    @abstractmethod
    async def probe_agent(
        self,
        target: ProbeTarget,
        key: str,
        *,
        forced_tools: bool,
        tools: bool = True,
        effort: bool = False,
    ) -> ProbeResult: ...


class RouteSource(StrEnum):
    WORKSPACE = "workspace"
    PLATFORM = "platform"


@dataclass(frozen=True, slots=True)
class Route:
    source: RouteSource
    workspace_id: WorkspaceId
    purpose: Purpose
    kind: ProviderKind | None
    model: str
    max_output_tokens: int
    identity: str
    provider_id: uuid.UUID | None = None
    input_usd_per_mtok: Decimal | None = None
    output_usd_per_mtok: Decimal | None = None
    usd_per_minute: Decimal | None = None
    person_daily_usd: Decimal | None = None
    effort: Effort | None = None
    effort_style: EffortStyle | None = None
    forced_tools: bool = True

    @property
    def offline(self) -> bool:
        return self.kind is None


@dataclass(frozen=True, slots=True)
class Caller:
    user_id: int | None = None
    operator_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None
    agent: str | None = None


@dataclass(frozen=True, slots=True)
class AssignedModel:
    provider_id: uuid.UUID
    provider_name: str
    kind: ProviderKind
    status: ProviderStatus
    disabled: bool
    model: str
    max_output_tokens: int
    input_usd_per_mtok: Decimal | None = None
    output_usd_per_mtok: Decimal | None = None
    usd_per_minute: Decimal | None = None
    person_daily_usd: Decimal | None = None
    forced_tools: bool = True


@dataclass(frozen=True, slots=True)
class UnreachableAssignment:
    provider_id: uuid.UUID
    model: str


@dataclass(frozen=True, slots=True)
class AssignedChatModel:
    listing: ChatModelListing
    provider: AssignedModel | None
    has_budget: bool


class AiRouting(ABC):
    @abstractmethod
    async def assignment(
        self, workspace_id: WorkspaceId, purpose: Purpose
    ) -> AssignedModel | UnreachableAssignment | None: ...

    @abstractmethod
    async def chat_model(
        self, workspace_id: WorkspaceId, ref: ModelRef | None
    ) -> AssignedChatModel | None: ...


class AiAdapters(ABC):
    @abstractmethod
    def generator(self, route: Route, caller: Caller) -> StepGenerator: ...

    @abstractmethod
    def explainer(self, route: Route, caller: Caller) -> ScriptExplainer: ...

    @abstractmethod
    def analyzer(self, route: Route, caller: Caller) -> VersionAnalyzer: ...


class CatalogUnsupportedError(Exception):
    pass


class ModelCatalogSource(ABC):
    @abstractmethod
    async def list(self, kind: ProviderKind, endpoint: str, key: str) -> Listing: ...
