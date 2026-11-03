from __future__ import annotations

import uuid
from typing import Any, ClassVar

import pytest

from src.app.application.capabilities import CAPABILITIES, DuplicateCapabilityError, registry
from src.app.application.capabilities.base import Capability, CapabilityModel
from src.app.application.common.policies.access_policy import (
    OperatorPrincipal,
    Permission,
    ScopedMachine,
    assert_can,
    assert_operator_can,
)
from src.app.core.errors.base import ForbiddenError
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import RiskClass
from src.app.domain.workspaces.value_objects import WorkspaceId

HOME = WorkspaceId(uuid.uuid4())
ELSEWHERE = WorkspaceId(uuid.uuid4())
CHOSEN = uuid.uuid4()


def operator(**overrides: Any) -> OperatorPrincipal:
    values: dict[str, Any] = {
        "operator_id": uuid.uuid4(),
        "workspace_id": HOME,
        "key_id": uuid.uuid4(),
        "risk_ceiling": RiskClass.ACT,
        "capabilities": None,
        "selector": {"env": "prod"},
        "playbook_ids": frozenset({CHOSEN}),
    }
    values.update(overrides)
    return OperatorPrincipal(**values)


def test_an_operator_never_satisfies_a_person_permission() -> None:
    with pytest.raises(ForbiddenError):
        assert_can(operator(), HOME, Permission.VIEW)  # type: ignore[arg-type]


def test_one_machine_outside_the_selector_refuses_the_whole_call_naming_it() -> None:
    with pytest.raises(OperatorRefusedError) as refused:
        assert_operator_can(
            operator(),
            workspace_id=HOME,
            machines=[ScopedMachine(HOME, {"env": "prod"}), ScopedMachine(HOME, {"env": "dev"})],
        )

    assert (refused.value.code, refused.value.bound) == ("out_of_scope", "selector env=prod")


def test_another_workspace_is_not_found_before_any_bound_is_named() -> None:
    with pytest.raises(OperatorRefusedError) as refused:
        assert_operator_can(operator(), workspace_id=ELSEWHERE, playbook_id=uuid.uuid4())

    assert refused.value.code == "not_found"


def test_a_playbook_outside_the_list_is_out_of_scope_and_the_chosen_one_passes() -> None:
    assert_operator_can(operator(), workspace_id=HOME, playbook_id=CHOSEN)
    with pytest.raises(OperatorRefusedError) as refused:
        assert_operator_can(operator(), workspace_id=HOME, playbook_id=uuid.uuid4())

    assert refused.value.bound == "playbook_ids"


def test_risk_classes_are_ordered_read_propose_act() -> None:
    assert RiskClass.PROPOSE.within(RiskClass.ACT)
    assert not RiskClass.ACT.within(RiskClass.PROPOSE)
    assert not RiskClass.PROPOSE.within(RiskClass.READ)


class Twin(Capability[CapabilityModel, CapabilityModel]):
    name: ClassVar[str] = "list_machines"
    summary: ClassVar[str] = "a second capability under a taken name"
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = CapabilityModel
    output_model: ClassVar[type[CapabilityModel]] = CapabilityModel

    async def __call__(
        self, caller: OperatorPrincipal, request: CapabilityModel
    ) -> CapabilityModel:
        return request


def test_two_capabilities_under_one_name_fail_and_every_model_forbids_extra_fields() -> None:
    with pytest.raises(DuplicateCapabilityError):
        registry((*CAPABILITIES.values(), Twin))
    for cls in CAPABILITIES.values():
        assert cls.input_model.model_config.get("extra") == "forbid", cls.name
        assert cls.output_model.model_config.get("extra") == "forbid", cls.name
