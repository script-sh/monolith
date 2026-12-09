from __future__ import annotations

import uuid
from typing import Any

import pytest

from src.app.application.capabilities.auto_apply import ApplyApprovedVersion
from src.app.application.capabilities.gate import CapabilityGate
from src.app.application.capabilities.pipeline import InvokeCapability, refusal
from src.app.application.common.ports.assistant_sessions import LiveSession
from src.app.domain.assistant.access_mode import AccessMode
from src.app.domain.operators.operator import (
    KeyHolder,
    OperatorKind,
    OperatorState,
    RiskClass,
)
from src.app.domain.users.entities.api_token import hash_secret
from src.app.domain.workspaces.value_objects import Role, WorkspaceId
from tests.unit.application.test_capability_gate import (
    KEY,
    REGISTRY,
    Events,
    Limiter,
    Resolver,
    Route,
    UnitOfWork,
    Workspaces,
    an_operator,
)


class Operators:
    def __init__(self, holder: KeyHolder, frozen: bool) -> None:
        self.holder = holder
        self._frozen = frozen

    async def by_key(self, key_hash: str) -> KeyHolder | None:
        return self.holder if key_hash == hash_secret(KEY) else None

    async def frozen(self, workspace_id: WorkspaceId) -> bool:
        return self._frozen

    async def touch_key(self, key_id: uuid.UUID, older_than: Any) -> None:
        return None


class Sessions:
    def __init__(self, session: LiveSession | None) -> None:
        self._session = session

    async def live(
        self, session_id: uuid.UUID, lease_token: uuid.UUID | None = None
    ) -> LiveSession | None:
        return self._session


def build(
    *,
    frozen: bool,
    paused: bool,
    role: Role,
    ceiling: RiskClass,
    session_state: str = "active",
    access_mode: AccessMode = AccessMode.NORMAL,
) -> tuple[CapabilityGate, InvokeCapability, uuid.UUID]:
    operator = an_operator(ceiling, None)
    operator.kind = OperatorKind.ASSISTANT
    if paused:
        operator.state = OperatorState.PAUSED
    holder = KeyHolder(uuid.uuid4(), False, operator)
    session_id = uuid.uuid4()
    session = LiveSession(
        session_id=session_id,
        workspace_id=operator.workspace_id,
        operator_id=operator.id,
        user_id=7,
        role=role,
        state=session_state,
        stop_requested=False,
        over_allotment=False,
        access_mode=access_mode,
    )
    operators: Any = Operators(holder, frozen)
    sessions: Any = Sessions(session)
    workspaces: Any = Workspaces()
    unit: Any = UnitOfWork()
    events: Any = Events()
    route: Any = Route()
    gate = CapabilityGate(operators, workspaces, Limiter(), unit, sessions, REGISTRY)
    pipeline = InvokeCapability(
        operators, events, workspaces, Resolver(), Limiter(), unit, sessions, route, REGISTRY
    )
    return gate, pipeline, session_id


@pytest.mark.parametrize(
    ("frozen", "paused", "expected"),
    [
        (True, False, "workspace_frozen"),
        (False, True, "operator_paused"),
        (True, True, "workspace_frozen"),
    ],
)
async def test_frozen_and_paused_refuse_a_chat_in_the_list_and_in_the_call(
    frozen: bool, paused: bool, expected: str
) -> None:
    gate, pipeline, session_id = build(
        frozen=frozen, paused=paused, role=Role.OWNER, ceiling=RiskClass.ACT
    )

    admission = await gate.admit(KEY)
    assert admission is not None
    listed = await gate.listable(admission, session_id, session_id)
    refused = [
        (await pipeline.execute(KEY, name, {}, session_id=session_id, lease_token=session_id)).error
        for name in REGISTRY
    ]

    assert listed == []
    assert [error["code"] for error in refused if error is not None] == [expected] * len(REGISTRY)


@pytest.mark.parametrize(
    ("session_state", "ceiling", "role"),
    [
        ("active", RiskClass.READ, Role.VIEWER),
        ("active", RiskClass.PROPOSE, Role.VIEWER),
        ("active", RiskClass.ACT, Role.VIEWER),
        ("active", RiskClass.READ, Role.EDITOR),
        ("active", RiskClass.PROPOSE, Role.EDITOR),
        ("active", RiskClass.ACT, Role.EDITOR),
        ("active", RiskClass.ACT, Role.OWNER),
        ("paused", RiskClass.ACT, Role.OWNER),
        ("ended", RiskClass.ACT, Role.OWNER),
    ],
)
async def test_a_chat_lists_exactly_what_it_may_call_whatever_its_role_ceiling_and_state(
    role: Role, ceiling: RiskClass, session_state: str
) -> None:
    gate, pipeline, session_id = build(
        frozen=False, paused=False, role=role, ceiling=ceiling, session_state=session_state
    )

    admission = await gate.admit(KEY)
    assert admission is not None
    listed = {view.name for view in await gate.listable(admission, session_id, session_id)}
    callable_names = {
        name
        for name in REGISTRY
        if (await pipeline.execute(KEY, name, {}, session_id=session_id, lease_token=session_id)).ok
    }

    assert listed == callable_names
    if session_state != "active":
        assert listed == set()
    elif role is Role.VIEWER:
        assert "proposes" not in listed
        assert "acts" not in listed


async def test_read_turn_refuses_proposals_even_for_an_owner() -> None:
    gate, pipeline, session_id = build(
        frozen=False,
        paused=False,
        role=Role.OWNER,
        ceiling=RiskClass.PROPOSE,
        access_mode=AccessMode.READ,
    )
    admission = await gate.admit(KEY)
    assert admission is not None
    listed = {view.name for view in await gate.listable(admission, session_id, session_id)}
    assert "proposes" not in listed
    result = await pipeline.execute(
        KEY, "proposes", {}, session_id=session_id, lease_token=session_id
    )
    assert result.error is not None and result.error["code"] == "risk_exceeded"


@pytest.mark.parametrize(
    ("mode", "role", "allowed"),
    [
        (AccessMode.NORMAL, Role.OWNER, False),
        (AccessMode.READ, Role.OWNER, False),
        (AccessMode.AUTO, Role.EDITOR, False),
        (AccessMode.AUTO, Role.ADMIN, True),
    ],
)
def test_auto_tools_require_an_admin_in_auto(mode: AccessMode, role: Role, allowed: bool) -> None:
    operator = an_operator(RiskClass.PROPOSE, None)
    operator.kind = OperatorKind.ASSISTANT
    session = LiveSession(
        uuid.uuid4(),
        operator.workspace_id,
        operator.id,
        7,
        role,
        "active",
        False,
        False,
        access_mode=mode,
    )
    result = refusal(operator, False, session, ApplyApprovedVersion.name, ApplyApprovedVersion)
    assert (result is None) is allowed
