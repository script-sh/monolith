from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from pydantic import ValidationError

from src.app.application.capabilities import CAPABILITIES
from src.app.application.common.policies.access_policy import OperatorPrincipal, SessionGrant
from src.app.application.common.policies.operator_standing import session_cap, standing
from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.core.logging.logger import get_logger
from src.app.domain.assistant.mode import ChatMode
from src.app.domain.fleet.facts import chat_view
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import (
    KEY_TOUCH_EVERY,
    NewEvent,
    OperatorKind,
    OperatorState,
    RiskClass,
    looks_like_a_key,
)
from src.app.domain.users.entities.api_token import hash_secret

if TYPE_CHECKING:
    import uuid

    from src.app.application.ai.agent_route import AgentRoute
    from src.app.application.capabilities.base import Capability
    from src.app.application.common.ports.assistant_sessions import (
        AssistantSessions,
        LiveSession,
    )
    from src.app.application.common.ports.capability_resolver import CapabilityResolver
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.operators.operator import (
        KeyHolder,
        Operator,
        OperatorEventLog,
        OperatorRepository,
    )
    from src.app.domain.workspaces.repositories import WorkspaceRepository

logger = get_logger(__name__)

LIMIT_WINDOW_SECONDS: Final = 60
LIMITER_DOWN_RETRY: Final = 10

UNAUTHENTICATED: Final = OperatorRefusedError(
    "unauthenticated", "This key does not open anything. Ask an admin for a live operator key."
)


@dataclass(frozen=True, slots=True)
class CallResult:
    ok: bool
    output: dict[str, Any] | None = None
    error: dict[str, Any] | None = None

    @classmethod
    def refused(cls, refusal: OperatorRefusedError) -> CallResult:
        error: dict[str, Any] = {"code": refusal.code, "message": refusal.message}
        for name in ("bound", "reason", "retry_after", "errors"):
            value = getattr(refusal, name)
            if value is not None:
                error[name] = value
        return cls(ok=False, error=error)


MODE_RESTRICTED: Final = OperatorRefusedError(
    "mode_restricted",
    "Playbook mode drafts and proposes playbooks; it never acts on or targets machines.",
    bound="mode playbook",
)


def rolls_out(request: object, field: str | None) -> bool:
    rollout = None if field is None else getattr(request, field, None)
    return rollout is not None and (
        getattr(rollout, "machine_ids", None) is not None
        or getattr(rollout, "selector", None) is not None
    )


FAILED: Final = OperatorRefusedError(
    "failed", "The call failed on the platform's side. Nothing it began was kept; try again later."
)


def principal(holder: KeyHolder, session: LiveSession | None = None) -> OperatorPrincipal:
    operator = holder.operator
    return OperatorPrincipal(
        operator_id=operator.id,
        workspace_id=operator.workspace_id,
        key_id=holder.key_id,
        risk_ceiling=operator.risk_ceiling,
        capabilities=None if operator.capabilities is None else frozenset(operator.capabilities),
        selector=operator.selector,
        playbook_ids=None if operator.playbook_ids is None else frozenset(operator.playbook_ids),
        session=None
        if session is None
        else SessionGrant(
            session_id=session.session_id,
            user_id=session.user_id,
            lease_token=session.lease_token,
            turn_started_at=session.turn_started_at,
            mode=session.mode,
        ),
    )


async def live_session(
    sessions: AssistantSessions,
    operator: Operator,
    session_id: uuid.UUID | None,
    lease_token: uuid.UUID | None,
) -> LiveSession | None:
    """A request from the assistant's key counts as a chat's only while it also carries the
    lease of the wake-up running that chat's turn (B5 F10)."""
    if operator.kind is not OperatorKind.ASSISTANT or session_id is None or lease_token is None:
        return None
    return await sessions.live(session_id, lease_token)


async def background_session(
    sessions: AssistantSessions, operator: Operator, session_id: uuid.UUID | None
) -> LiveSession | None:
    """The worker's re-check of a call the gate admitted earlier: the turn may have ended, so
    the chat only has to be live."""
    if operator.kind is not OperatorKind.ASSISTANT or session_id is None:
        return None
    return await sessions.live(session_id)


async def authenticate(
    operators: OperatorRepository, workspaces: WorkspaceRepository, bearer: str | None
) -> KeyHolder | None:
    if bearer is None or not looks_like_a_key(bearer):
        return None
    holder = await operators.by_key(hash_secret(bearer))
    if (
        holder is None
        or holder.key_revoked
        or holder.operator.state is OperatorState.REVOKED
        or await workspaces.get(holder.operator.workspace_id) is None
    ):
        return None
    return holder


def refusal(
    operator: Operator,
    frozen: bool,
    session: LiveSession | None,
    name: str,
    cls: type[Capability[Any, Any]] | None,
) -> OperatorRefusedError | None:
    held = standing(operator, frozen, session)
    if held is not None:
        return held
    if cls is None:
        return OperatorRefusedError(
            "unknown_capability", f"There is no capability named {name[:100]!r}."
        )
    if not cls.risk.within(operator.risk_ceiling):
        return OperatorRefusedError(
            "risk_exceeded",
            f"{name} is a {cls.risk} capability; this operator may only {operator.risk_ceiling}.",
            bound=f"risk ceiling {operator.risk_ceiling}",
        )
    if session is not None and operator.kind is OperatorKind.ASSISTANT:
        cap = session_cap(session)
        if not cls.risk.within(cap):
            return OperatorRefusedError(
                "risk_exceeded",
                f"{name} is a {cls.risk} capability; this chat's person may only {cap}.",
                bound=f"session cap {cap}",
            )
        if session.mode is ChatMode.PLAYBOOK and cls.machine_action:
            return MODE_RESTRICTED
    if operator.capabilities is not None and name not in operator.capabilities:
        return OperatorRefusedError(
            "not_allowed",
            f"{name} is not among the capabilities this operator is allowed.",
            bound="capabilities",
        )
    return None


class InvokeCapability:
    def __init__(
        self,
        operators: OperatorRepository,
        events: OperatorEventLog,
        workspaces: WorkspaceRepository,
        resolver: CapabilityResolver,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
        sessions: AssistantSessions,
        agent_route: AgentRoute,
        capabilities: dict[str, type[Capability[Any, Any]]] | None = None,
    ) -> None:
        self._operators = operators
        self._events = events
        self._workspaces = workspaces
        self._resolver = resolver
        self._limiter = limiter
        self._unit_of_work = unit_of_work
        self._sessions = sessions
        self._agent_route = agent_route
        self._capabilities = CAPABILITIES if capabilities is None else capabilities

    async def execute(
        self,
        bearer: str | None,
        name: str,
        raw: object,
        *,
        session_id: uuid.UUID | None = None,
        lease_token: uuid.UUID | None = None,
    ) -> CallResult:
        started = time.monotonic()
        holder = await authenticate(self._operators, self._workspaces, bearer)
        if holder is None:
            await self._unit_of_work.rollback()
            return CallResult.refused(UNAUTHENTICATED)
        cls = self._capabilities.get(name)
        session = await live_session(self._sessions, holder.operator, session_id, lease_token)
        caller = principal(holder, session)
        recorded = session_id if holder.operator.kind is OperatorKind.ASSISTANT else None
        risk = None if cls is None else cls.risk
        try:
            output = await self._run(caller, holder, session, cls, name, raw)
        except OperatorRefusedError as refusal:
            return await self._settle(caller, name, risk, started, "refused", refusal, recorded)
        except Exception:
            logger.exception("Capability %s failed", name)
            return await self._settle(caller, name, risk, started, "failed", FAILED, recorded)
        read = () if cls is None or recorded is None else tuple(sorted(cls.machines_read(output)))
        try:
            await self._record(caller, name, risk, started, "ok", None, recorded, read)
            await self._unit_of_work.commit()
        except Exception:
            logger.exception("Could not record the call of %s; nothing was kept", name)
            await self._unit_of_work.rollback()
            return CallResult.refused(FAILED)
        return CallResult(ok=True, output=output)

    async def _run(
        self,
        caller: OperatorPrincipal,
        holder: KeyHolder,
        session: LiveSession | None,
        cls: type[Capability[Any, Any]] | None,
        name: str,
        raw: object,
    ) -> dict[str, Any]:
        refused = refusal(
            holder.operator, await self._operators.frozen(caller.workspace_id), session, name, cls
        )
        if refused is not None:
            raise refused
        if cls is None:
            raise FAILED
        if cls.spends_model and session is not None and session.over_allotment:
            raise OperatorRefusedError(
                "session_cap",
                "This chat has used its allotment; a new message from the person continues it.",
                bound="session allotment",
            )
        await self._limit(caller, cls.risk, holder.operator.limits.calls_per_minute)
        try:
            request = cls.input_model.model_validate(raw)
        except ValidationError as invalid:
            raise OperatorRefusedError(
                "invalid_input",
                "The input does not match this capability's schema.",
                errors=[
                    {"loc": ".".join(str(part) for part in error["loc"]), "msg": error["msg"]}
                    for error in invalid.errors()
                ],
            ) from invalid
        if (
            session is not None
            and session.mode is ChatMode.PLAYBOOK
            and rolls_out(request, cls.rollout_field)
        ):
            raise MODE_RESTRICTED
        capability = await self._resolver.resolve(cls)
        result = await capability(caller, request)
        output = cls.output_model.model_validate(result.model_dump()).model_dump(mode="json")
        if caller.session is not None and cls.fact_fields:
            routed = await self._agent_route.available(caller.workspace_id)
            for field in cls.fact_fields:
                output[field] = chat_view(output.get(field)) if routed else None
        return output

    async def _limit(self, caller: OperatorPrincipal, risk: RiskClass, per_minute: int) -> None:
        key = f"operator:calls:{caller.operator_id}"
        if caller.session is not None:
            key = f"{key}:user:{caller.session.user_id}"
        try:
            decision = await self._limiter.consume(
                key, limit=per_minute, window_seconds=LIMIT_WINDOW_SECONDS
            )
        except RateLimiterUnavailableError as down:
            if risk is RiskClass.READ:
                return
            raise OperatorRefusedError(
                "rate_limited",
                "The rate limiter is unavailable, so nothing but reads is allowed; retry shortly.",
                retry_after=LIMITER_DOWN_RETRY,
            ) from down
        if not decision.allowed:
            raise OperatorRefusedError(
                "rate_limited",
                f"This operator may make {per_minute} calls a minute.",
                bound="calls_per_minute",
                retry_after=decision.retry_after_seconds,
            )

    async def _settle(
        self,
        caller: OperatorPrincipal,
        name: str,
        risk: RiskClass | None,
        started: float,
        outcome: str,
        refusal: OperatorRefusedError,
        session_id: uuid.UUID | None,
    ) -> CallResult:
        await self._unit_of_work.rollback()
        try:
            await self._record(caller, name, risk, started, outcome, refusal.code, session_id)
            await self._unit_of_work.commit()
        except Exception:
            logger.exception("Could not record the refused call of %s", name)
            await self._unit_of_work.rollback()
            return CallResult.refused(FAILED)
        return CallResult.refused(refusal)

    async def _record(
        self,
        caller: OperatorPrincipal,
        name: str,
        risk: RiskClass | None,
        started: float,
        outcome: str,
        code: str | None,
        session_id: uuid.UUID | None,
        machine_ids: tuple[uuid.UUID, ...] = (),
    ) -> None:
        await self._events.record(
            NewEvent(
                workspace_id=caller.workspace_id,
                operator_id=caller.operator_id,
                key_id=caller.key_id,
                capability=name,
                risk=risk,
                outcome=outcome,
                code=code,
                duration_ms=int((time.monotonic() - started) * 1000),
                session_id=session_id,
                machine_ids=machine_ids,
            )
        )
        await self._operators.touch_key(caller.key_id, KEY_TOUCH_EVERY)
