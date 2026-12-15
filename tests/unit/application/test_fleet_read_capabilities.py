from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any, cast

import pytest

from src.app.application.capabilities.fleet_reads import (
    ConsistencyInput,
    FleetHealthInput,
    GetFleetConsistency,
    GetFleetHealth,
    SearchInventory,
    SearchInventoryInput,
)
from src.app.application.common.policies.access_policy import OperatorPrincipal
from src.app.domain.fleet.inventory import SearchGroup, SearchHit
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import RiskClass
from src.app.domain.workspaces.value_objects import WorkspaceId

WORKSPACE = WorkspaceId(uuid.uuid4())
OPEN = OperatorPrincipal(
    operator_id=uuid.uuid4(),
    workspace_id=WORKSPACE,
    key_id=uuid.uuid4(),
    risk_ceiling=RiskClass.READ,
    capabilities=None,
    selector=None,
    playbook_ids=None,
)
BOUNDED = replace(OPEN, selector={"role": "web"})


class Trap:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"{name} must not be reached for a bounded operator")


class Searching:
    async def find(self, *args: Any) -> tuple[list[SearchGroup], int]:
        hits = [
            SearchHit(uuid.uuid4(), "web\n1", "1.24.0", "/usr", {}),
            SearchHit(uuid.uuid4(), "web-2", "1.24.0", "/usr", {}),
            SearchHit(uuid.uuid4(), "web-3", "1.18.0", "/usr", {}),
        ]
        return [SearchGroup("package", "nginx", hits)], 1


@pytest.mark.parametrize(
    "capability, request_",
    [
        (GetFleetHealth(cast("Any", Trap())), FleetHealthInput()),
        (SearchInventory(cast("Any", Trap())), SearchInventoryInput(query="nginx")),
        (GetFleetConsistency(cast("Any", Trap())), ConsistencyInput(label="role")),
    ],
)
async def test_an_operator_bounded_to_a_selector_cannot_read_the_whole_fleet(
    capability: Any, request_: Any
) -> None:
    with pytest.raises(OperatorRefusedError) as refused:
        await capability(BOUNDED, request_)
    assert refused.value.code == "out_of_scope"


async def test_inventory_groups_machines_by_version_and_cleans_their_names() -> None:
    out = await SearchInventory(cast("Any", Searching()))(OPEN, SearchInventoryInput(query="nginx"))
    versions = {item.version: item for item in out.found[0].versions}
    assert versions["1.24.0"].machines == 2
    assert versions["1.18.0"].names == ["web-3"]
    assert all("\n" not in name for item in versions.values() for name in item.names)
