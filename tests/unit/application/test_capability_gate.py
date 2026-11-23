from __future__ import annotations

import tomllib
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import pytest

from src.app.application.capabilities.base import Capability, CapabilityModel
from src.app.application.capabilities.gate import CapabilityGate
from src.app.application.capabilities.pipeline import InvokeCapability
from src.app.application.common.ports.capability_resolver import CapabilityResolver
from src.app.application.common.ports.rate_limiter import RateLimitDecision, RateLimiter
from src.app.domain.operators.operator import (
    KeyHolder,
    Limits,
    NewEvent,
    Operator,
    OperatorState,
    RiskClass,
)
from src.app.domain.users.entities.api_token import hash_secret
from src.app.domain.workspaces.value_objects import WorkspaceId

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import OperatorPrincipal

ROOT = Path(__file__).resolve().parents[3]
KEY = "ssok_" + "k" * 43


class Empty(CapabilityModel):
    pass


def double(name: str, risk: RiskClass) -> type[Capability[Any, Any]]:
    class Double(Capability[Empty, Empty]):
        summary: ClassVar[str] = name
        input_model: ClassVar[type[CapabilityModel]] = Empty
        output_model: ClassVar[type[CapabilityModel]] = Empty

        async def __call__(self, caller: OperatorPrincipal, request: Empty) -> Empty:
            return Empty()

    Double.name = name
    Double.risk = risk
    return Double


REGISTRY = {
    "reads": double("reads", RiskClass.READ),
    "proposes": double("proposes", RiskClass.PROPOSE),
    "acts": double("acts", RiskClass.ACT),
}


class Operators:
    def __init__(self, operator: Operator) -> None:
        self.holder = KeyHolder(uuid.uuid4(), False, operator)

    async def by_key(self, key_hash: str) -> KeyHolder | None:
        return self.holder if key_hash == hash_secret(KEY) else None

    async def frozen(self, workspace_id: WorkspaceId) -> bool:
        return False

    async def touch_key(self, key_id: uuid.UUID, older_than: timedelta) -> None:
        return None


class Workspaces:
    async def get(self, workspace_id: WorkspaceId) -> object:
        return object()


class Events:
    async def record(self, event: NewEvent) -> None:
        return None


class Sessions:
    async def live(self, session_id: uuid.UUID, lease_token: uuid.UUID | None = None) -> None:
        return None


class Route:
    async def available(self, workspace_id: WorkspaceId) -> bool:
        return False


class Resolver(CapabilityResolver):
    async def resolve[C](self, cls: type[C]) -> C:
        return cls()


class Limiter(RateLimiter):
    async def consume(self, key: str, *, limit: int, window_seconds: int) -> RateLimitDecision:
        return RateLimitDecision(allowed=True, retry_after_seconds=0)

    async def usage(self, key: str, *, window_seconds: int) -> int:
        return 0


class UnitOfWork:
    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


def an_operator(ceiling: RiskClass, allowed: tuple[str, ...] | None) -> Operator:
    return Operator(
        id=uuid.uuid4(),
        workspace_id=WorkspaceId(uuid.uuid4()),
        name="agent",
        state=OperatorState.ACTIVE,
        risk_ceiling=ceiling,
        capabilities=allowed,
        selector=None,
        playbook_ids=None,
        limits=Limits(),
        created_by_user_id=None,
        created_by_username=None,
        created_at=datetime.now(UTC),
    )


@pytest.mark.parametrize("ceiling", list(RiskClass))
@pytest.mark.parametrize("allowed", [None, ("reads",), ("proposes",), ("acts",)])
async def test_a_tool_is_listed_exactly_when_the_pipeline_would_not_refuse_it(
    ceiling: RiskClass, allowed: tuple[str, ...] | None
) -> None:
    operators: Any = Operators(an_operator(ceiling, allowed))
    workspaces: Any = Workspaces()
    unit: Any = UnitOfWork()
    events: Any = Events()
    sessions: Any = Sessions()
    route: Any = Route()
    gate = CapabilityGate(operators, workspaces, Limiter(), unit, sessions, REGISTRY)
    pipeline = InvokeCapability(
        operators,
        events,
        workspaces,
        Resolver(),
        Limiter(),
        unit,
        sessions,
        route,
        REGISTRY,
    )

    admission = await gate.admit(KEY)
    assert admission is not None
    listed = {view.name for view in await gate.listable(admission)}
    callable_names = {name for name in REGISTRY if (await pipeline.execute(KEY, name, {})).ok}

    assert listed == callable_names


def test_the_mcp_boundary_forbids_every_application_package_but_capabilities() -> None:
    contracts = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["importlinter"]
    boundary = next(
        contract
        for contract in contracts["contracts"]
        if contract["source_modules"] == ["src.app.mcp"]
    )
    packages = {
        f"src.app.application.{path.name}"
        for path in (ROOT / "src" / "app" / "application").iterdir()
        if path.is_dir() and not path.name.startswith("__") and path.name != "capabilities"
    }

    assert packages <= set(boundary["forbidden_modules"])
    assert "src.app.domain" in boundary["forbidden_modules"]
