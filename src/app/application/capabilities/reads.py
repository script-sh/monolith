from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Literal
from uuid import UUID

from pydantic import Field

from src.app.application.capabilities.base import Capability, CapabilityModel
from src.app.application.common.policies.access_policy import (
    ScopedMachine,
    assert_operator_can,
)
from src.app.domain.fleet.errors import InvalidLabelsError
from src.app.domain.fleet.machine import (
    MACHINE_PLAYBOOKS_WINDOW,
    Machine,
    MachineQuery,
    Selector,
)
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import RiskClass
from src.app.domain.playbooks.repositories.playbook_repository import PlaybookFilter
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import OperatorPrincipal
    from src.app.domain.fleet.machine import MachinePlaybooks, MachineRepository
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.steps.repositories.step_repository import StepRepository

_Limit = Annotated[int, Field(ge=1, le=200)]


class MachinePlaybookOut(CapabilityModel):
    playbook_id: UUID
    title: str
    version_id: UUID
    version_number: int
    current: bool
    last_at: datetime
    via: Literal["pull", "apply"]


class MachineSummary(CapabilityModel):
    id: UUID
    name: str
    labels: dict[str, str]
    os: str | None
    arch: str | None
    online: bool
    last_seen_at: datetime | None
    playbooks: list[MachinePlaybookOut]


async def _playbooks_of(
    playbooks: MachinePlaybooks,
    caller: OperatorPrincipal,
    machines: list[Machine],
    now: datetime,
) -> dict[UUID, list[MachinePlaybookOut]]:
    found = await playbooks.of(
        caller.workspace_id,
        [machine.id for machine in machines],
        now - MACHINE_PLAYBOOKS_WINDOW,
        caller.playbook_ids,
    )
    return {
        machine_id: [
            MachinePlaybookOut(
                playbook_id=item.playbook_id,
                title=item.title,
                version_id=item.version_id,
                version_number=item.version_number,
                current=item.current,
                last_at=item.last_at,
                via="apply" if item.via == "apply" else "pull",
            )
            for item in items
            if caller.covers_playbook(item.playbook_id)
        ]
        for machine_id, items in found.items()
    }


def _summary(
    machine: Machine, now: datetime, playbooks: dict[UUID, list[MachinePlaybookOut]]
) -> MachineSummary:
    os = " ".join(part for part in (machine.facts_os_id, machine.facts_os_version_id) if part)
    return MachineSummary(
        id=machine.id,
        name=machine.name,
        labels=machine.labels,
        os=os or None,
        arch=machine.facts_arch,
        online=machine.online(now),
        last_seen_at=machine.last_seen_at,
        playbooks=playbooks.get(machine.id, []),
    )


def _merged(caller: OperatorPrincipal, text: str | None) -> dict[str, str] | None:
    try:
        asked = Selector.parse(text).pairs
    except InvalidLabelsError as invalid:
        raise OperatorRefusedError(
            "invalid_input", invalid.message, errors=[{"loc": "selector", "msg": invalid.message}]
        ) from invalid
    own = dict(caller.selector or {})
    if any(key in own and own[key] != value for key, value in asked.items()):
        return None
    return {**own, **asked}


class ListMachinesInput(CapabilityModel):
    selector: Annotated[str | None, Field(max_length=1000)] = None
    status: Literal["online", "offline"] | None = None
    playbook_id: UUID | None = None
    limit: _Limit = 50


class ListMachinesOutput(CapabilityModel):
    machines: list[MachineSummary]


class ListMachines(Capability[ListMachinesInput, ListMachinesOutput]):
    name: ClassVar[str] = "list_machines"
    summary: ClassVar[str] = (
        "List the workspace's live enrolled machines this operator may address, optionally "
        "narrowed by a label selector (role=web,env=prod), online status and a playbook they "
        "pulled or applied in the last 30 days."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = ListMachinesInput
    output_model: ClassVar[type[CapabilityModel]] = ListMachinesOutput
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = (("machines", "id"),)

    def __init__(self, machines: MachineRepository, playbooks: MachinePlaybooks) -> None:
        self._machines = machines
        self._playbooks = playbooks

    async def __call__(
        self, caller: OperatorPrincipal, request: ListMachinesInput
    ) -> ListMachinesOutput:
        pairs = _merged(caller, request.selector)
        if request.playbook_id is not None:
            assert_operator_can(
                caller, workspace_id=caller.workspace_id, playbook_id=request.playbook_id
            )
        if pairs is None:
            return ListMachinesOutput(machines=[])
        now = datetime.now(UTC)
        found, _ = await self._machines.browse(
            caller.workspace_id,
            MachineQuery(
                selector=Selector(pairs),
                status=request.status,
                limit=request.limit,
                playbook_id=request.playbook_id,
            ),
            now,
        )
        live = [listing.machine for listing in found if listing.machine.revoked_at is None]
        playbooks = await _playbooks_of(self._playbooks, caller, live, now)
        return ListMachinesOutput(machines=[_summary(machine, now, playbooks) for machine in live])


class GetMachineInput(CapabilityModel):
    machine_id: UUID


class GetMachineOutput(CapabilityModel):
    machine: MachineSummary
    facts: dict[str, Any] | None


class GetMachine(Capability[GetMachineInput, GetMachineOutput]):
    name: ClassVar[str] = "get_machine"
    summary: ClassVar[str] = (
        "One machine this operator may address, with its facts: OS, kernel, architecture, "
        "memory, disks, installed packages and services."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = GetMachineInput
    output_model: ClassVar[type[CapabilityModel]] = GetMachineOutput
    fact_fields: ClassVar[tuple[str, ...]] = ("facts",)
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = (("machine", "id"),)

    def __init__(self, machines: MachineRepository, playbooks: MachinePlaybooks) -> None:
        self._machines = machines
        self._playbooks = playbooks

    async def __call__(
        self, caller: OperatorPrincipal, request: GetMachineInput
    ) -> GetMachineOutput:
        found = await self._machines.get(request.machine_id)
        if found is None or found.machine.revoked_at is not None:
            raise OperatorRefusedError("not_found", "No live machine has that id.")
        machine = found.machine
        assert_operator_can(
            caller,
            workspace_id=machine.workspace_id,
            machines=[ScopedMachine(machine.workspace_id, machine.labels)],
        )
        now = datetime.now(UTC)
        return GetMachineOutput(
            machine=_summary(
                machine, now, await _playbooks_of(self._playbooks, caller, [machine], now)
            ),
            facts=await self._machines.facts_of(machine),
        )


class VersionSummary(CapabilityModel):
    id: UUID
    number: int
    targets: list[str]


class PlaybookSummary(CapabilityModel):
    id: UUID
    title: str
    current_version: VersionSummary


class ListPlaybooksInput(CapabilityModel):
    limit: _Limit = 50


class ListPlaybooksOutput(CapabilityModel):
    playbooks: list[PlaybookSummary]


class ListPlaybooks(Capability[ListPlaybooksInput, ListPlaybooksOutput]):
    name: ClassVar[str] = "list_playbooks"
    summary: ClassVar[str] = "List the workspace's playbooks this operator may use."
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = ListPlaybooksInput
    output_model: ClassVar[type[CapabilityModel]] = ListPlaybooksOutput

    def __init__(self, playbooks: PlaybookRepository) -> None:
        self._playbooks = playbooks

    async def __call__(
        self, caller: OperatorPrincipal, request: ListPlaybooksInput
    ) -> ListPlaybooksOutput:
        listed, _ = await self._playbooks.list_in(caller.workspace_id, 200, 0, PlaybookFilter())
        within = [listing for listing in listed if caller.covers_playbook(listing.id)]
        return ListPlaybooksOutput(
            playbooks=[
                PlaybookSummary(
                    id=listing.id,
                    title=listing.title,
                    current_version=VersionSummary(
                        id=listing.current_version.id,
                        number=listing.current_version.version_number,
                        targets=list(listing.current_version.targets),
                    ),
                )
                for listing in within[: request.limit]
            ]
        )


class GetPlaybookInput(CapabilityModel):
    playbook_id: UUID


class PlaybookStep(CapabilityModel):
    index: int
    payload: dict[str, Any]
    context: dict[str, Any]


class GetPlaybookOutput(CapabilityModel):
    id: UUID
    title: str
    current_version: VersionSummary
    steps: list[PlaybookStep]


class GetPlaybook(Capability[GetPlaybookInput, GetPlaybookOutput]):
    name: ClassVar[str] = "get_playbook"
    summary: ClassVar[str] = (
        "One playbook this operator may use, with its current version's typed steps."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = GetPlaybookInput
    output_model: ClassVar[type[CapabilityModel]] = GetPlaybookOutput

    def __init__(
        self, playbooks: PlaybookRepository, versions: VersionRepository, steps: StepRepository
    ) -> None:
        self._playbooks = playbooks
        self._versions = versions
        self._steps = steps

    async def __call__(
        self, caller: OperatorPrincipal, request: GetPlaybookInput
    ) -> GetPlaybookOutput:
        playbook = await self._playbooks.get(PlaybookId(request.playbook_id))
        if playbook is None:
            raise OperatorRefusedError("not_found", "No playbook has that id.")
        assert_operator_can(
            caller, workspace_id=playbook.workspace_id, playbook_id=request.playbook_id
        )
        version = await self._versions.get_current(playbook.id)
        if version is None:
            raise OperatorRefusedError("not_found", "That playbook has no current version.")
        stored = await self._steps.get_many([step.step_hash for step in version.steps])
        return GetPlaybookOutput(
            id=request.playbook_id,
            title=playbook.title.value,
            current_version=VersionSummary(
                id=version.id.value,
                number=version.version_number,
                targets=[target.value for target in version.targets.values],
            ),
            steps=[
                PlaybookStep(
                    index=step.index,
                    payload=dict(stored[step.step_hash].payload),
                    context=step.context.model_dump(mode="json", exclude_none=True),
                )
                for step in sorted(version.steps, key=lambda each: each.index)
            ],
        )
