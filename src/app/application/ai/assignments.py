from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.ai.budget import (
    BudgetNeedsCostError,
    record_test_usage,
)
from src.app.application.ai.providers import (
    InvalidModelError,
    ProviderNotFoundError,
    open_key,
    spend_test,
    status_after_test,
)
from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.ai_models import (
    ProbeOutcome,
    ProbeTarget,
    RouteSource,
    UnreachableAssignment,
)
from src.app.core.errors.base import ConflictError, FieldError, ValidationError
from src.app.domain.ai.assignments import (
    DEFAULT_OUTPUT_TOKENS,
    MAX_OUTPUT_TOKENS,
    MAX_PRICE,
    MIN_OUTPUT_TOKENS,
    Assignment,
    Purpose,
)
from src.app.domain.ai.budget import has_cost_source
from src.app.domain.ai.providers import MAX_MODEL, TRANSCRIBING_KINDS, ProviderScope
from src.app.domain.workspaces.activity import Action

if TYPE_CHECKING:
    import uuid
    from decimal import Decimal

    from src.app.application.ai.resolve import ResolveModel
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.ai_ledger import AiLedger
    from src.app.application.common.ports.ai_models import AiRouting, ProviderProbe
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.application.common.ports.secret_box import SecretBox
    from src.app.application.common.ports.transcriber import TranscriptionProbe
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.ai.assignments import AssignmentRepository
    from src.app.domain.ai.budget import BudgetRepository
    from src.app.domain.ai.providers import ProviderRepository
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.repositories import WorkspaceRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

ROUTED_PURPOSES = tuple(Purpose)
ASSIGNABLE_PURPOSES = frozenset(Purpose) - {Purpose.AGENT}


class InvalidPurposeError(ValidationError):
    field = "purpose"


class InvalidMaxOutputTokensError(ValidationError):
    field = "max_output_tokens"


class InvalidPriceError(ValidationError):
    field = "input_usd_per_mtok"

    def __init__(self) -> None:
        super().__init__(
            f"Prices are given together, each from 0 to {MAX_PRICE} dollars per million tokens."
        )


class InvalidMinutePriceError(ValidationError):
    field = "usd_per_minute"


class TokenPricesOnTranscriptionError(ValidationError):
    field = "input_usd_per_mtok"

    def __init__(self) -> None:
        super().__init__("Dictation is priced per audio minute, not per token.")


class PurposeUnsupportedError(ValidationError):
    code = "ai_purpose_unsupported"
    field = "provider_id"

    def __init__(self) -> None:
        super().__init__(
            "This kind of provider cannot do dictation: use OpenAI or an OpenAI-compatible server."
        )


class PurposeMovedError(ValidationError):
    code = "ai_purpose_moved"
    field = "purpose"

    def __init__(self) -> None:
        super().__init__("The assistant's models are chosen on the chat models list now.")


class ProviderIsDisabledError(ConflictError):
    code = "ai_provider_is_disabled"

    def __init__(self) -> None:
        super().__init__("This provider is disabled; enable it before assigning it.")


class AssignmentTestFailedError(ValidationError):
    code = "ai_test_failed"

    def __init__(self, outcome: ProbeOutcome) -> None:
        super().__init__(f"The model did not pass the connection test ({outcome.value}).")
        self.outcome = outcome

    @property
    def fields(self) -> list[FieldError]:
        return [FieldError(field="model", code=self.outcome.value, message=self.message)]


@dataclass(frozen=True, slots=True)
class AssignmentDTO:
    purpose: str
    provider_id: uuid.UUID
    provider_name: str
    kind: str
    model: str
    max_output_tokens: int
    updated_at: datetime
    input_usd_per_mtok: Decimal | None
    output_usd_per_mtok: Decimal | None
    usd_per_minute: Decimal | None


@dataclass(frozen=True, slots=True)
class RouteDTO:
    purpose: str
    source: str
    provider_kind: str | None
    provider_name: str | None
    model: str | None
    usable: bool


def check_prices(input_price: Decimal | None, output_price: Decimal | None) -> None:
    if (input_price is None) != (output_price is None):
        raise InvalidPriceError
    for price in (input_price, output_price):
        if price is None:
            continue
        exponent = price.as_tuple().exponent
        if (
            not price.is_finite()
            or not 0 <= price <= MAX_PRICE
            or not isinstance(exponent, int)
            or exponent < -4
        ):
            raise InvalidPriceError


def _check_minute_price(price: Decimal | None) -> None:
    if price is None:
        return
    exponent = price.as_tuple().exponent
    if (
        not price.is_finite()
        or not 0 <= price <= MAX_PRICE
        or not isinstance(exponent, int)
        or exponent < -4
    ):
        raise InvalidMinutePriceError(
            f"The price is 0 to {MAX_PRICE} dollars per audio minute, up to 4 decimals."
        )


def purpose_of(raw: str) -> Purpose:
    try:
        return Purpose(raw)
    except ValueError as exc:
        raise InvalidPurposeError("Unknown purpose.") from exc


class ListAssignments:
    def __init__(self, assignments: AssignmentRepository) -> None:
        self._assignments = assignments

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> list[AssignmentDTO]:
        assert_can(actor, workspace_id, Permission.MANAGE)
        return [
            AssignmentDTO(
                purpose=found.assignment.purpose.value,
                provider_id=found.assignment.provider_id,
                provider_name=found.provider_name,
                kind=found.provider_kind.value,
                model=found.assignment.model,
                max_output_tokens=found.assignment.max_output_tokens,
                updated_at=found.assignment.updated_at,
                input_usd_per_mtok=found.assignment.input_usd_per_mtok,
                output_usd_per_mtok=found.assignment.output_usd_per_mtok,
                usd_per_minute=found.assignment.usd_per_minute,
            )
            for found in await self._assignments.listing(workspace_id)
            if found.assignment.purpose in ASSIGNABLE_PURPOSES
        ]


class SetAssignment:
    def __init__(
        self,
        providers: ProviderRepository,
        assignments: AssignmentRepository,
        budgets: BudgetRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        box: SecretBox,
        probe: ProviderProbe,
        transcription_probe: TranscriptionProbe,
        limiter: RateLimiter,
        ledger: AiLedger,
    ) -> None:
        self._transcription_probe = transcription_probe
        self._providers = providers
        self._assignments = assignments
        self._budgets = budgets
        self._workspaces = workspaces
        self._ledger = ledger
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._box = box
        self._probe = probe
        self._limiter = limiter

    async def execute(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        purpose: str,
        *,
        provider_id: uuid.UUID,
        model: str,
        max_output_tokens: int | None,
        input_usd_per_mtok: Decimal | None = None,
        output_usd_per_mtok: Decimal | None = None,
        usd_per_minute: Decimal | None = None,
    ) -> AssignmentDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        chosen_purpose = purpose_of(purpose)
        if chosen_purpose not in ASSIGNABLE_PURPOSES:
            raise PurposeMovedError
        transcribing = chosen_purpose is Purpose.TRANSCRIBE
        if transcribing:
            if input_usd_per_mtok is not None or output_usd_per_mtok is not None:
                raise TokenPricesOnTranscriptionError
            if max_output_tokens is not None:
                raise InvalidMaxOutputTokensError("Dictation has no output token limit.")
            _check_minute_price(usd_per_minute)
        else:
            if usd_per_minute is not None:
                raise InvalidMinutePriceError("Only dictation is priced per audio minute.")
            check_prices(input_usd_per_mtok, output_usd_per_mtok)
        chosen = model.strip()
        if not 1 <= len(chosen) <= MAX_MODEL:
            raise InvalidModelError(f"A model is 1 to {MAX_MODEL} characters.")
        tokens = DEFAULT_OUTPUT_TOKENS if max_output_tokens is None else max_output_tokens
        if not MIN_OUTPUT_TOKENS <= tokens <= MAX_OUTPUT_TOKENS:
            raise InvalidMaxOutputTokensError(
                f"Output tokens are {MIN_OUTPUT_TOKENS} to {MAX_OUTPUT_TOKENS}."
            )
        provider = await self._providers.get(workspace_id, provider_id)
        if provider is None:
            raise ProviderNotFoundError
        if provider.disabled_at is not None:
            raise ProviderIsDisabledError
        if transcribing and provider.kind not in TRANSCRIBING_KINDS:
            raise PurposeUnsupportedError
        await spend_test(self._limiter, provider.scope)
        key = open_key(self._box, provider)
        await self._unit_of_work.rollback()

        target = ProbeTarget(
            kind=provider.kind,
            endpoint=provider.endpoint,
            pinned=True,
            model=chosen,
            max_output_tokens=tokens,
        )
        result = (
            await self._transcription_probe.probe(target, key, usd_per_minute)
            if transcribing
            else await self._probe.probe(target, key)
        )
        await self._workspaces.lock(workspace_id)
        await record_test_usage(
            self._ledger,
            ProviderScope.of_workspace(workspace_id),
            provider,
            chosen,
            result,
            actor.user_id.value,
            (input_usd_per_mtok, output_usd_per_mtok),
        )

        now = datetime.now(UTC)
        await self._providers.record_test(
            provider_id,
            status_after_test(result.outcome),
            None if result.outcome is ProbeOutcome.OK else result.outcome.value,
            now,
        )
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.AI_PROVIDER_TESTED,
            {"provider_id": str(provider_id), "model": chosen, "outcome": result.outcome.value},
            now,
        )
        if result.outcome is not ProbeOutcome.OK:
            await self._unit_of_work.commit()
            raise AssignmentTestFailedError(result.outcome)

        await self._workspaces.lock(workspace_id)
        current = await self._providers.get(workspace_id, provider_id)
        if current is None:
            raise ProviderNotFoundError
        if current.disabled_at is not None:
            raise ProviderIsDisabledError
        if await self._budgets.get(workspace_id) is not None and not has_cost_source(
            current.kind, input_usd_per_mtok, chosen_purpose, usd_per_minute
        ):
            await self._unit_of_work.commit()
            raise BudgetNeedsCostError
        await self._assignments.upsert(
            Assignment(
                workspace_id=workspace_id,
                purpose=chosen_purpose,
                provider_id=provider_id,
                model=chosen,
                max_output_tokens=tokens,
                updated_by=actor.user_id,
                updated_at=now,
                input_usd_per_mtok=input_usd_per_mtok,
                output_usd_per_mtok=output_usd_per_mtok,
                usd_per_minute=usd_per_minute,
            )
        )
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.AI_ASSIGNMENT_SET,
            {
                "purpose": chosen_purpose.value,
                "provider_id": str(provider_id),
                "model": chosen,
            },
            now,
        )
        await self._unit_of_work.commit()
        return AssignmentDTO(
            purpose=chosen_purpose.value,
            provider_id=provider_id,
            provider_name=current.name,
            kind=current.kind.value,
            model=chosen,
            max_output_tokens=tokens,
            updated_at=now,
            input_usd_per_mtok=input_usd_per_mtok,
            output_usd_per_mtok=output_usd_per_mtok,
            usd_per_minute=usd_per_minute,
        )


class RemoveAssignment:
    def __init__(
        self, assignments: AssignmentRepository, unit_of_work: UnitOfWork, activity: ActivityLog
    ) -> None:
        self._assignments = assignments
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(self, actor: Principal, workspace_id: WorkspaceId, purpose: str) -> None:
        assert_can(actor, workspace_id, Permission.MANAGE)
        chosen = purpose_of(purpose)
        if await self._assignments.remove(workspace_id, chosen):
            await self._activity.record(
                workspace_id,
                actor.user_id,
                Action.AI_ASSIGNMENT_REMOVED,
                {"purpose": chosen.value},
                datetime.now(UTC),
            )
        await self._unit_of_work.commit()


class ListRoutes:
    def __init__(self, routing: AiRouting, resolve: ResolveModel) -> None:
        self._routing = routing
        self._resolve = resolve

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> list[RouteDTO]:
        assert_can(actor, workspace_id, Permission.VIEW)
        return [await self._route(workspace_id, purpose) for purpose in ROUTED_PURPOSES]

    async def _route(self, workspace_id: WorkspaceId, purpose: Purpose) -> RouteDTO:
        if purpose is Purpose.AGENT:
            return await self._chat_route(workspace_id)
        assigned = await self._routing.assignment(workspace_id, purpose)
        usable = await self._resolve.usable(workspace_id, purpose, platform_allowed=True)
        if isinstance(assigned, UnreachableAssignment):
            return RouteDTO(
                purpose.value, RouteSource.WORKSPACE.value, None, None, assigned.model, usable=False
            )
        if assigned is not None:
            return RouteDTO(
                purpose=purpose.value,
                source=RouteSource.WORKSPACE.value,
                provider_kind=assigned.kind.value,
                provider_name=assigned.provider_name,
                model=assigned.model,
                usable=usable is not None,
            )
        if usable is None:
            return RouteDTO(purpose.value, "none", None, None, None, usable=False)
        return RouteDTO(
            purpose=purpose.value,
            source=RouteSource.PLATFORM.value,
            provider_kind=None if usable.kind is None else usable.kind.value,
            provider_name=None,
            model=usable.model,
            usable=True,
        )

    async def _chat_route(self, workspace_id: WorkspaceId) -> RouteDTO:
        found = await self._routing.chat_model(workspace_id, None)
        usable = await self._resolve.usable_chat(workspace_id, None, platform_allowed=True)
        if found is not None and found.provider is not None:
            return RouteDTO(
                purpose=Purpose.AGENT.value,
                source=RouteSource.WORKSPACE.value,
                provider_kind=found.provider.kind.value,
                provider_name=found.provider.provider_name,
                model=found.provider.model,
                usable=usable is not None,
            )
        if usable is None:
            return RouteDTO(Purpose.AGENT.value, "none", None, None, None, usable=False)
        return RouteDTO(
            purpose=Purpose.AGENT.value,
            source=RouteSource.PLATFORM.value,
            provider_kind=None if usable.kind is None else usable.kind.value,
            provider_name=None,
            model=usable.model,
            usable=True,
        )
