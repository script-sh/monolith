from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

from src.app.application.capabilities import CAPABILITIES
from src.app.application.common.policies.access_policy import Permission, allows, assert_can
from src.app.application.common.ports.ai_models import RouteSource
from src.app.domain.assistant.mode import OFFERED_MODES, VIEWER_MODES, ChatMode
from src.app.domain.fleet.errors import InvalidLabelsError
from src.app.domain.fleet.machine import Selector
from src.app.domain.operators.errors import (
    InvalidOperatorError,
    KeyLimitError,
    OperatorKeyNotFoundError,
    OperatorKindError,
    OperatorLimitError,
    OperatorNameTakenError,
    OperatorNotFoundError,
    OperatorNotPausedError,
    OperatorRevokedError,
)
from src.app.domain.operators.operator import (
    EVENTS_PAGE,
    ID_NOT_SEEN,
    KEY_DISPLAY,
    MAX_CAPABILITIES,
    MAX_LIVE_KEYS,
    MAX_OPERATORS,
    MAX_PLAYBOOKS,
    Limits,
    Operator,
    OperatorKind,
    OperatorState,
    RiskClass,
    new_assistant,
    new_key,
    operator_name,
)
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.users.entities.api_token import hash_secret
from src.app.domain.workspaces.activity import Action

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.application.ai.agent_route import AgentRoute, DictationRoute, DictationView
    from src.app.application.ai.chat_models import ChatModelChoices, ChatModelDTO
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.ai_allowance import AiAllowance
    from src.app.application.common.ports.ai_models import Route
    from src.app.application.common.ports.assistant_sessions import AssistantSessions
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.change_requests.request import ChangeRequestRepository
    from src.app.domain.machine_jobs.job import JobRepository
    from src.app.domain.operators.operator import (
        OperatorEvent,
        OperatorEventLog,
        OperatorKey,
        OperatorRepository,
    )
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.value_objects import WorkspaceId


@dataclass(frozen=True, slots=True)
class OperatorSettings:
    fields: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Created:
    operator: Operator
    secret: str


@dataclass(frozen=True, slots=True)
class NewKey:
    key: OperatorKey
    secret: str


class ManageOperators:
    def __init__(
        self,
        operators: OperatorRepository,
        events: OperatorEventLog,
        playbooks: PlaybookRepository,
        requests: ChangeRequestRepository,
        jobs: JobRepository,
        activity: ActivityLog,
        unit_of_work: UnitOfWork,
        sessions: AssistantSessions,
    ) -> None:
        self._operators = operators
        self._events = events
        self._playbooks = playbooks
        self._requests = requests
        self._jobs = jobs
        self._activity = activity
        self._unit_of_work = unit_of_work
        self._sessions = sessions

    async def listing(
        self, actor: Principal, workspace_id: WorkspaceId
    ) -> tuple[list[Operator], bool]:
        assert_can(actor, workspace_id, Permission.MANAGE)
        return await self._operators.list_for(workspace_id), await self._operators.frozen(
            workspace_id
        )

    async def create(
        self, actor: Principal, workspace_id: WorkspaceId, settings: OperatorSettings
    ) -> Created:
        assert_can(actor, workspace_id, Permission.MANAGE)
        values = await self._validated(workspace_id, settings.fields)
        name = values.get("name")
        if not isinstance(name, str):
            raise InvalidOperatorError("name", "An operator needs a name.")
        await self._operators.lock_workspace(workspace_id)
        if await self._operators.count_live(workspace_id) >= MAX_OPERATORS:
            raise OperatorLimitError(MAX_OPERATORS)
        if await self._operators.name_taken(workspace_id, name, None):
            raise OperatorNameTakenError
        now = datetime.now(UTC)
        operator = Operator(
            id=uuid.uuid7(),
            workspace_id=workspace_id,
            name=name,
            state=OperatorState.ACTIVE,
            risk_ceiling=values.get("risk_ceiling", RiskClass.READ),
            capabilities=values.get("capabilities"),
            selector=values.get("selector"),
            playbook_ids=values.get("playbook_ids"),
            limits=values.get("limits", Limits()),
            created_by_user_id=actor.user_id.value,
            created_by_username=None,
            created_at=now,
        )
        await self._operators.add(operator)
        secret = new_key()
        key = await self._operators.add_key(operator.id, hash_secret(secret), secret[:KEY_DISPLAY])
        operator.keys = [key]
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.OPERATOR_CREATED,
            {"operator_id": str(operator.id), "name": name, **_described(values)},
            now,
        )
        await self._unit_of_work.commit()
        return Created(operator, secret)

    async def update(
        self, actor: Principal, operator_id: uuid.UUID, settings: OperatorSettings
    ) -> Operator:
        operator = await self._live(actor, operator_id)
        values = await self._validated(operator.workspace_id, settings.fields)
        if operator.kind is OperatorKind.ASSISTANT and "name" in values:
            raise InvalidOperatorError("name", "The assistant's name is fixed.")
        if "name" in values and await self._operators.name_taken(
            operator.workspace_id, values["name"], operator.id
        ):
            raise OperatorNameTakenError
        for name, value in values.items():
            setattr(operator, name, value)
        if values:
            await self._operators.save(operator)
            await self._activity.record(
                operator.workspace_id,
                actor.user_id,
                Action.OPERATOR_CHANGED,
                {"operator_id": str(operator.id), **_described(values)},
                datetime.now(UTC),
            )
        await self._unit_of_work.commit()
        return await self._reloaded(operator.id)

    async def pause(self, actor: Principal, operator_id: uuid.UUID) -> Operator:
        operator = await self._live(actor, operator_id)
        if operator.state is OperatorState.ACTIVE:
            operator.state = OperatorState.PAUSED
            await self._changed_state(actor, operator, Action.OPERATOR_PAUSED)
        return await self._reloaded(operator.id)

    async def resume(self, actor: Principal, operator_id: uuid.UUID) -> Operator:
        operator = await self._live(actor, operator_id)
        if operator.state is not OperatorState.PAUSED:
            raise OperatorNotPausedError
        operator.state = OperatorState.ACTIVE
        await self._changed_state(actor, operator, Action.OPERATOR_RESUMED)
        return await self._reloaded(operator.id)

    async def revoke(self, actor: Principal, operator_id: uuid.UUID) -> None:
        operator = await self._find(actor, operator_id)
        if operator.kind is OperatorKind.ASSISTANT:
            await self.switch_off(actor, operator.workspace_id)
            return
        if await self._retire(operator.id):
            await self._activity.record(
                operator.workspace_id,
                actor.user_id,
                Action.OPERATOR_REVOKED,
                {"operator_id": str(operator.id)},
                datetime.now(UTC),
            )
            await self._unit_of_work.commit()

    async def switch_off(self, actor: Principal, workspace_id: WorkspaceId) -> None:
        assert_can(actor, workspace_id, Permission.MANAGE)
        await self._operators.lock_workspace(workspace_id)
        now = datetime.now(UTC)
        if not await self._operators.assistant_off(workspace_id):
            await self._operators.set_assistant_off(workspace_id, True)
            await self._activity.record(workspace_id, actor.user_id, Action.ASSISTANT_OFF, {}, now)
        assistant = await self._operators.live_assistant(workspace_id)
        if assistant is not None:
            await self._retire(assistant.id)
        await self._sessions.end_all(workspace_id)
        await self._sessions.forget_key(workspace_id)
        await self._unit_of_work.commit()

    async def switch_on(self, actor: Principal, workspace_id: WorkspaceId) -> None:
        assert_can(actor, workspace_id, Permission.MANAGE)
        await self._operators.lock_workspace(workspace_id)
        now = datetime.now(UTC)
        if await self._operators.assistant_off(workspace_id):
            await self._operators.set_assistant_off(workspace_id, False)
            await self._activity.record(workspace_id, actor.user_id, Action.ASSISTANT_ON, {}, now)
        if await self._operators.live_assistant(workspace_id) is None:
            created = new_assistant(workspace_id, now)
            await self._operators.add(created)
            await self._activity.record(
                workspace_id,
                actor.user_id,
                Action.ASSISTANT_CREATED,
                {"operator_id": str(created.id)},
                now,
            )
        await self._unit_of_work.commit()

    async def _retire(self, operator_id: uuid.UUID) -> bool:
        await self._operators.lock_operator(operator_id, share=False)
        operator = await self._reloaded(operator_id)
        if operator.state is OperatorState.REVOKED:
            return False
        operator.state = OperatorState.REVOKED
        operator.revoked_at = datetime.now(UTC)
        await self._operators.save(operator)
        await self._operators.revoke_all_keys(operator.id)
        await self._requests.withdraw_pending(operator_id=operator.id)
        await self._requests.cancel_waiting(operator_id=operator.id, reason="operator revoked")
        await self._jobs.cancel_operator_jobs(operator_id=operator.id, error="operator revoked")
        return True

    async def add_key(self, actor: Principal, operator_id: uuid.UUID) -> NewKey:
        operator = await self._live(actor, operator_id)
        if operator.kind is OperatorKind.ASSISTANT:
            raise OperatorKindError
        await self._operators.lock_workspace(operator.workspace_id)
        fresh = await self._reloaded(operator.id)
        if len(fresh.live_keys) >= MAX_LIVE_KEYS:
            raise KeyLimitError(MAX_LIVE_KEYS)
        secret = new_key()
        key = await self._operators.add_key(operator.id, hash_secret(secret), secret[:KEY_DISPLAY])
        await self._activity.record(
            operator.workspace_id,
            actor.user_id,
            Action.OPERATOR_KEY_CREATED,
            {"operator_id": str(operator.id), "key_id": str(key.id), "prefix": key.prefix},
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()
        return NewKey(key, secret)

    async def revoke_key(self, actor: Principal, operator_id: uuid.UUID, key_id: uuid.UUID) -> None:
        operator = await self._find(actor, operator_id)
        if operator.kind is OperatorKind.ASSISTANT:
            raise OperatorKindError
        revoked = await self._operators.revoke_key(operator.id, key_id)
        if revoked is None:
            raise OperatorKeyNotFoundError
        if revoked:
            await self._activity.record(
                operator.workspace_id,
                actor.user_id,
                Action.OPERATOR_KEY_REVOKED,
                {"operator_id": str(operator.id), "key_id": str(key_id)},
                datetime.now(UTC),
            )
        await self._unit_of_work.commit()

    async def events(
        self, actor: Principal, operator_id: uuid.UUID, limit: int, offset: int
    ) -> tuple[Sequence[OperatorEvent], int, dict[uuid.UUID, int]]:
        """The calls, and for the assistant how often each chat's model named an id no tool had
        returned (`id_not_seen`, B5 F9) - a sign of text steering it."""
        operator = await self._find(actor, operator_id)
        items, total = await self._events.page(operator.id, min(limit, EVENTS_PAGE), offset)
        unseen = (
            await self._sessions.refusals(operator.id, ID_NOT_SEEN, EVENTS_PAGE)
            if operator.kind is OperatorKind.ASSISTANT
            else {}
        )
        return items, total, unseen

    async def set_frozen(self, actor: Principal, workspace_id: WorkspaceId, frozen: bool) -> None:
        assert_can(actor, workspace_id, Permission.MANAGE)
        await self._operators.lock_workspace(workspace_id)
        if await self._operators.frozen(workspace_id) != frozen:
            await self._operators.set_frozen(workspace_id, frozen)
            if frozen:
                await self._requests.cancel_waiting(
                    workspace_id=workspace_id, reason="operators frozen"
                )
                await self._jobs.cancel_operator_jobs(
                    workspace_id=workspace_id, error="operators frozen"
                )
            await self._activity.record(
                workspace_id,
                actor.user_id,
                Action.OPERATORS_FROZEN if frozen else Action.OPERATORS_UNFROZEN,
                {},
                datetime.now(UTC),
            )
        await self._unit_of_work.commit()

    async def _find(self, actor: Principal, operator_id: uuid.UUID) -> Operator:
        operator = await self._operators.get(operator_id)
        if operator is None:
            raise OperatorNotFoundError
        assert_can(actor, operator.workspace_id, Permission.MANAGE)
        return operator

    async def _live(self, actor: Principal, operator_id: uuid.UUID) -> Operator:
        operator = await self._find(actor, operator_id)
        if operator.state is OperatorState.REVOKED:
            raise OperatorRevokedError
        return operator

    async def _reloaded(self, operator_id: uuid.UUID) -> Operator:
        operator = await self._operators.get(operator_id)
        if operator is None:
            raise OperatorNotFoundError
        return operator

    async def _changed_state(self, actor: Principal, operator: Operator, action: Action) -> None:
        await self._operators.save(operator)
        await self._activity.record(
            operator.workspace_id,
            actor.user_id,
            action,
            {"operator_id": str(operator.id)},
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()

    async def _validated(self, workspace_id: WorkspaceId, fields: dict[str, Any]) -> dict[str, Any]:
        values: dict[str, Any] = {}
        if "name" in fields:
            values["name"] = operator_name(str(fields["name"] or ""))
        if "risk_ceiling" in fields:
            values["risk_ceiling"] = RiskClass(fields["risk_ceiling"] or RiskClass.READ)
        if "capabilities" in fields:
            values["capabilities"] = _capabilities(fields["capabilities"])
        if "selector" in fields:
            values["selector"] = _selector(fields["selector"])
        if "playbook_ids" in fields:
            values["playbook_ids"] = await self._playbook_ids(workspace_id, fields["playbook_ids"])
        if "limits" in fields:
            values["limits"] = Limits.parse(fields["limits"])
        return values

    async def _playbook_ids(
        self, workspace_id: WorkspaceId, given: list[uuid.UUID] | None
    ) -> tuple[uuid.UUID, ...] | None:
        if given is None:
            return None
        chosen = tuple(dict.fromkeys(given))
        if len(chosen) > MAX_PLAYBOOKS:
            raise InvalidOperatorError("playbook_ids", f"Choose at most {MAX_PLAYBOOKS} playbooks.")
        for playbook_id in chosen:
            playbook = await self._playbooks.get(PlaybookId(playbook_id))
            if playbook is None or playbook.workspace_id != workspace_id:
                raise InvalidOperatorError(
                    "playbook_ids", f"{playbook_id} is not a playbook of this workspace."
                )
        return chosen


@dataclass(frozen=True, slots=True)
class AllowanceView:
    limit_usd: Decimal
    spent_usd: Decimal


@dataclass(frozen=True, slots=True)
class AssistantStatus:
    enabled: bool
    operator_id: uuid.UUID | None
    usable: bool
    source: Literal["workspace", "platform", "none"]
    model: str | None
    dictation: DictationView
    allowance: AllowanceView | None = None
    modes: tuple[ChatMode, ...] = VIEWER_MODES
    models: tuple[ChatModelDTO, ...] = ()
    default_model: uuid.UUID | None = None


class ManageAssistant:
    def __init__(
        self,
        operators: OperatorRepository,
        manage: ManageOperators,
        agent: AgentRoute,
        allowance: AiAllowance,
        dictation: DictationRoute,
        choices: ChatModelChoices,
    ) -> None:
        self._choices = choices
        self._allowance = allowance
        self._operators = operators
        self._manage = manage
        self._agent = agent
        self._dictation = dictation

    async def status(self, actor: Principal, workspace_id: WorkspaceId) -> AssistantStatus:
        assert_can(actor, workspace_id, Permission.VIEW)
        return await self._status(actor, workspace_id)

    async def set_enabled(
        self, actor: Principal, workspace_id: WorkspaceId, enabled: bool
    ) -> AssistantStatus:
        assert_can(actor, workspace_id, Permission.MANAGE)
        if enabled:
            await self._manage.switch_on(actor, workspace_id)
        else:
            await self._manage.switch_off(actor, workspace_id)
        return await self._status(actor, workspace_id)

    async def _status(self, actor: Principal, workspace_id: WorkspaceId) -> AssistantStatus:
        enabled = not await self._operators.assistant_off(workspace_id)
        assistant = await self._operators.live_assistant(workspace_id)
        route = await self._agent.route(workspace_id)
        dictation = await self._dictation.view(actor, workspace_id, assistant_enabled=enabled)
        models = tuple(await self._choices.listed(workspace_id))
        platform = (
            await self._choices.platform_route(workspace_id)
            if any(found.source == "platform" and found.usable for found in models)
            else None
        )
        return AssistantStatus(
            enabled=enabled,
            operator_id=None if assistant is None else assistant.id,
            usable=enabled and route is not None,
            source="none" if route is None else route.source.value,
            model=None if route is None else route.model,
            dictation=dictation,
            allowance=await self._view(actor, platform or route, dictation),
            modes=OFFERED_MODES
            if allows(actor.role_in(workspace_id), Permission.EDIT)
            else VIEWER_MODES,
            models=models,
            default_model=next((found.id for found in models if found.is_default), None),
        )

    async def _view(
        self, actor: Principal, route: Route | None, dictation: DictationView
    ) -> AllowanceView | None:
        limit = self._allowance.limit_usd
        agent_billed = (
            route is not None and route.source is RouteSource.PLATFORM and not route.offline
        )
        if not (agent_billed or dictation.platform_billed) or limit <= 0:
            return None
        spent = await self._allowance.spent(actor.user_id.value)
        return AllowanceView(limit, Decimal(0) if spent is None else spent)


def _capabilities(given: list[str] | None) -> tuple[str, ...] | None:
    if given is None:
        return None
    chosen = tuple(dict.fromkeys(given))
    unknown = [name for name in chosen if name not in CAPABILITIES]
    if unknown or len(chosen) > MAX_CAPABILITIES:
        raise InvalidOperatorError(
            "capabilities", f"Not capabilities: {', '.join(unknown) or 'too many'}."
        )
    return chosen


def _selector(given: str | None) -> dict[str, str] | None:
    if given is None or not given.strip():
        return None
    try:
        return Selector.parse(given).pairs
    except InvalidLabelsError as invalid:
        raise InvalidOperatorError("selector", invalid.message) from invalid


def _described(values: dict[str, Any]) -> dict[str, Any]:
    described: dict[str, Any] = {}
    for name, value in values.items():
        if isinstance(value, Limits):
            described[name] = value.document()
        elif isinstance(value, tuple):
            described[name] = [str(item) for item in value]
        elif isinstance(value, RiskClass):
            described[name] = value.value
        else:
            described[name] = value
    return described
