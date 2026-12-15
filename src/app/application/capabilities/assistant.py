from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal, NoReturn, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.app.application.ai.errors import (
    RATE_LIMIT_FALLBACK_SECONDS,
    AiProviderDownError,
    AiRateLimitedError,
    AiUnassignedError,
    refusal_for,
)
from src.app.application.capabilities.pipeline import authenticate, live_session
from src.app.application.common.policies.operator_standing import standing
from src.app.application.common.ports.agent_model import AgentRequest
from src.app.application.common.ports.ai_models import Caller, ProviderError
from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.core.errors.base import AppError
from src.app.core.logging.logger import get_logger
from src.app.domain.ai.providers import ProviderFailure
from src.app.domain.operators.operator import OperatorKind
from src.app.domain.playbooks.errors.generation_errors import GenerationUnavailableError
from src.app.domain.users.entities.api_token import hash_secret

if TYPE_CHECKING:
    import uuid
    from decimal import Decimal

    from src.app.application.ai.resolve import ResolveModel
    from src.app.application.common.ports.agent_model import AgentModel
    from src.app.application.common.ports.ai_models import Route
    from src.app.application.common.ports.assistant_sessions import AssistantSessions
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.ai.chat_models import Effort, ModelRef
    from src.app.domain.operators.operator import OperatorRepository
    from src.app.domain.workspaces.repositories import WorkspaceRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

logger = get_logger(__name__)

Agent = Literal["supervisor", "navigator", "playbooks", "fleet", "overview", "insights"]

AGENTS: Final = get_args(Agent)
MAX_TOOLS: Final = 64
MAX_MESSAGE_BYTES: Final = 2 * 1024 * 1024
WINDOW_SECONDS: Final = 60
PAUSING: Final = frozenset(
    {
        "session_cap",
        "ai_allowance_spent",
        "ai_person_limit_reached",
        "ai_budget_exceeded",
        "ai_insufficient_funds",
        "ai_cost_unknown",
        "ai_invalid_key",
        "ai_unassigned",
        "ai_provider_disabled",
        "ai_providers_disabled",
        "workspace_frozen",
        "operator_paused",
        "turn_message_missing",
        "ai_model_not_allowed",
        "ai_model_unavailable",
    }
)


class ModelRefusedError(Exception):
    def __init__(self, code: str, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after


class ModelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: Agent
    messages: Annotated[list[dict[str, Any]], Field(min_length=1)]
    tools: Annotated[list[dict[str, Any]], Field(max_length=MAX_TOOLS)] = Field(
        default_factory=list
    )
    tool_choice: Annotated[str, Field(min_length=1, max_length=64)] = "auto"


@dataclass(frozen=True, slots=True)
class ModelAdmission:
    operator_id: uuid.UUID
    workspace_id: WorkspaceId
    session_id: uuid.UUID
    user_id: int
    model: ModelRef | None = None
    effort: Effort | None = None


@dataclass(frozen=True, slots=True)
class ModelReply:
    message: dict[str, Any]
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None


def _tool_names(tools: list[dict[str, Any]]) -> set[str]:
    names: set[str] = set()
    for tool in tools:
        function = tool.get("function")
        if isinstance(function, dict) and isinstance(function.get("name"), str):
            names.add(function["name"])
    return names


class AssistantModelGate:
    def __init__(
        self,
        operators: OperatorRepository,
        workspaces: WorkspaceRepository,
        sessions: AssistantSessions,
        resolve: ResolveModel,
        models: AgentModel,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
        *,
        per_minute: int,
    ) -> None:
        self._operators = operators
        self._workspaces = workspaces
        self._sessions = sessions
        self._resolve = resolve
        self._models = models
        self._limiter = limiter
        self._unit_of_work = unit_of_work
        self._per_minute = per_minute

    async def admit(
        self,
        bearer: str | None,
        session_id: uuid.UUID | None,
        lease_token: uuid.UUID | None = None,
    ) -> ModelAdmission:
        try:
            return await self._admit(bearer, session_id, lease_token)
        finally:
            await self._unit_of_work.rollback()

    async def _admit(
        self, bearer: str | None, session_id: uuid.UUID | None, lease_token: uuid.UUID | None
    ) -> ModelAdmission:
        holder = await authenticate(self._operators, self._workspaces, bearer)
        if holder is None or bearer is None:
            raise ModelRefusedError("unauthenticated", "This key does not open anything.")
        operator = holder.operator
        if operator.kind is not OperatorKind.ASSISTANT:
            raise ModelRefusedError("operator_kind", "The model gateway serves only the assistant.")
        wait = await self._throttle(bearer)
        if wait is not None:
            raise ModelRefusedError("rate_limited", "Too many requests for this key.", wait)
        frozen = await self._operators.frozen(operator.workspace_id)
        session = await live_session(self._sessions, operator, session_id, lease_token)
        held = standing(operator, frozen, session)
        if held is not None:
            admission = (
                None
                if session is None
                or session.operator_id != operator.id
                or session.workspace_id != operator.workspace_id
                else ModelAdmission(
                    operator.id, operator.workspace_id, session.session_id, session.user_id
                )
            )
            await self._refuse(admission, held.code, held.message)
        if session is None:
            raise ModelRefusedError("session_required", "The assistant acts only inside a chat.")
        admission = ModelAdmission(
            operator.id,
            operator.workspace_id,
            session.session_id,
            session.user_id,
            session.model,
            session.effort,
        )
        if session.choice_lost:
            await self._refuse(
                admission,
                "turn_message_missing",
                "The message this turn answers is gone; send it again.",
            )
        if session.over_allotment:
            await self._refuse(
                admission,
                "session_cap",
                "This chat has used its allotment; a new message from the person continues it.",
            )
        return admission

    async def complete(self, admission: ModelAdmission, raw: object) -> ModelReply:
        try:
            body = ModelBody.model_validate(raw)
        except ValidationError as invalid:
            raise ModelRefusedError(
                "invalid_request", "The request does not match the gateway's schema."
            ) from invalid
        names = _tool_names(body.tools)
        if len(names) != len(body.tools):
            raise ModelRefusedError("invalid_request", "Every tool needs a distinct function name.")
        if body.tool_choice not in ("auto", "required") and body.tool_choice not in names:
            raise ModelRefusedError("invalid_request", "tool_choice names no tool of the request.")
        try:
            route = await self._resolve.resolve_chat(
                admission.workspace_id, admission.model, admission.effort, platform_allowed=True
            )
        except AppError as error:
            await self._unit_of_work.rollback()
            await self._refuse(admission, error.code, error.message)
        if route is None:
            await self._unit_of_work.rollback()
            unassigned = AiUnassignedError()
            await self._refuse(admission, unassigned.code, unassigned.message)
        await self._unit_of_work.rollback()
        caller = Caller(
            user_id=admission.user_id,
            operator_id=admission.operator_id,
            session_id=admission.session_id,
            agent=body.agent,
        )
        try:
            answer = await self._models.complete(
                route,
                caller,
                AgentRequest(
                    body.agent,
                    body.messages,
                    body.tools,
                    body.tool_choice if route.forced_tools else "auto",
                ),
            )
        except ProviderError as failure:
            translated = _translated(failure, route)
            await self._refuse(
                admission,
                translated.code,
                translated.message,
                getattr(translated, "retry_after_seconds", None),
            )
        except AppError as error:
            await self._refuse(
                admission, error.code, error.message, getattr(error, "retry_after_seconds", None)
            )
        except Exception:
            logger.exception("The model gateway failed")
            raise ModelRefusedError("failed", "The gateway failed; nothing was kept.") from None
        return ModelReply(
            answer.message, answer.input_tokens, answer.output_tokens, answer.cost_usd
        )

    async def _throttle(self, bearer: str) -> int | None:
        try:
            decision = await self._limiter.consume(
                f"rl:mcp:key:{hash_secret(bearer)}",
                limit=self._per_minute,
                window_seconds=WINDOW_SECONDS,
            )
        except RateLimiterUnavailableError:
            return None
        return None if decision.allowed else max(decision.retry_after_seconds, 1)

    async def _refuse(
        self,
        admission: ModelAdmission | None,
        code: str,
        message: str,
        retry_after: int | None = None,
    ) -> NoReturn:
        if admission is not None and code in PAUSING:
            try:
                await self._unit_of_work.rollback()
                await self._sessions.pause(admission.session_id, code)
                await self._unit_of_work.commit()
            except Exception:
                logger.exception("Could not pause chat %s on %s", admission.session_id, code)
                await self._unit_of_work.rollback()
        raise ModelRefusedError(code, message, retry_after)


def _translated(failure: ProviderError, route: Route) -> AppError:
    if route.provider_id is None:
        if failure.reason is ProviderFailure.RATE_LIMITED:
            return AiRateLimitedError(failure.retry_after or RATE_LIMIT_FALLBACK_SECONDS)
        return AiProviderDownError()
    refused = refusal_for(failure, route)
    if isinstance(refused, AppError) and not isinstance(refused, GenerationUnavailableError):
        return refused
    return AiProviderDownError()
