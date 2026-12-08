from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.app.application.capabilities import CAPABILITIES
from src.app.application.capabilities.pipeline import authenticate, live_session, refusal
from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.domain.operators.operator import RiskClass
from src.app.domain.users.entities.api_token import hash_secret

if TYPE_CHECKING:
    import uuid

    from src.app.application.capabilities.base import Capability
    from src.app.application.common.ports.assistant_sessions import AssistantSessions
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.operators.operator import OperatorRepository
    from src.app.domain.workspaces.repositories import WorkspaceRepository

WINDOW_SECONDS: Final = 60


@dataclass(frozen=True, slots=True)
class Admission:
    key: str
    key_hash: str
    operator_id: str


@dataclass(frozen=True, slots=True)
class ToolView:
    name: str
    description: str
    read_only: bool
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]


def input_schema(name: str) -> dict[str, Any] | None:
    cls = CAPABILITIES.get(name)
    return None if cls is None else cls.input_model.model_json_schema()


def is_read_only(cls: type[Capability[Any, Any]]) -> bool:
    return cls.risk is RiskClass.READ or cls.stores_nothing


def _view(cls: type[Capability[Any, Any]]) -> ToolView:
    return ToolView(
        name=cls.name,
        description=f"{cls.summary} (risk: {cls.risk})",
        read_only=is_read_only(cls),
        input_schema=cls.input_model.model_json_schema(),
        output_schema=cls.output_model.model_json_schema(),
    )


class CapabilityGate:
    def __init__(
        self,
        operators: OperatorRepository,
        workspaces: WorkspaceRepository,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
        sessions: AssistantSessions,
        capabilities: dict[str, type[Capability[Any, Any]]] | None = None,
    ) -> None:
        self._operators = operators
        self._workspaces = workspaces
        self._limiter = limiter
        self._unit_of_work = unit_of_work
        self._sessions = sessions
        self._capabilities = CAPABILITIES if capabilities is None else capabilities

    async def admit(self, bearer: str | None) -> Admission | None:
        try:
            holder = await authenticate(self._operators, self._workspaces, bearer)
        finally:
            await self._unit_of_work.rollback()
        if holder is None or bearer is None:
            return None
        return Admission(bearer, hash_secret(bearer), str(holder.operator.id))

    async def listable(
        self,
        admission: Admission,
        session_id: uuid.UUID | None = None,
        lease_token: uuid.UUID | None = None,
    ) -> list[ToolView]:
        try:
            holder = await authenticate(self._operators, self._workspaces, admission.key)
            if holder is None:
                return []
            frozen = await self._operators.frozen(holder.operator.workspace_id)
            session = await live_session(self._sessions, holder.operator, session_id, lease_token)
        finally:
            await self._unit_of_work.rollback()
        return [
            _view(cls)
            for name, cls in self._capabilities.items()
            if refusal(holder.operator, frozen, session, name, cls) is None
        ]

    async def throttle(self, admission: Admission, per_minute: int) -> int | None:
        try:
            decision = await self._limiter.consume(
                f"rl:mcp:key:{admission.key_hash}", limit=per_minute, window_seconds=WINDOW_SECONDS
            )
        except RateLimiterUnavailableError:
            return None
        return None if decision.allowed else max(decision.retry_after_seconds, 1)
