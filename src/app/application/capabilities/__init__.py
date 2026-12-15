from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from src.app.application.capabilities.ai import ExplainVersionCapability, GenerateStepsCapability
from src.app.application.capabilities.fleet_reads import (
    GetFleetConsistency,
    GetFleetHealth,
    SearchInventory,
)
from src.app.application.capabilities.insights import (
    GetAnalysis,
    GetJob,
    GetPlaybookStats,
    GetVersion,
    ListJobs,
    ListModules,
    ListPlaybookMachines,
    ListVersions,
    ListVulnerabilities,
)
from src.app.application.capabilities.machine_insight import (
    GetChangeImpact,
    GetInspection,
    GetMachineHealth,
    GetMachineMetrics,
    ListMachineChanges,
    ListRecommendations,
)
from src.app.application.capabilities.proposals import (
    GetChangeRequest,
    ListChangeRequests,
    OpenChangeRequest,
    ProposePlaybook,
    ProposeRollback,
    RequestDriftCheck,
    ValidateStepsCapability,
    WithdrawChangeRequest,
)
from src.app.application.capabilities.reads import (
    GetMachine,
    GetPlaybook,
    ListMachines,
    ListPlaybooks,
)
from src.app.application.capabilities.web import SearchWeb

if TYPE_CHECKING:
    from src.app.application.capabilities.base import Capability


class DuplicateCapabilityError(RuntimeError):
    pass


def registry(
    classes: tuple[type[Capability[Any, Any]], ...],
) -> dict[str, type[Capability[Any, Any]]]:
    named: dict[str, type[Capability[Any, Any]]] = {}
    for cls in classes:
        if cls.name in named:
            raise DuplicateCapabilityError(cls.name)
        named[cls.name] = cls
    return named


CAPABILITIES: Final = registry(
    (
        GenerateStepsCapability,
        ExplainVersionCapability,
        ListMachines,
        GetMachine,
        ListPlaybooks,
        GetPlaybook,
        GetVersion,
        ListVersions,
        GetPlaybookStats,
        ListPlaybookMachines,
        ListJobs,
        GetJob,
        ListVulnerabilities,
        GetMachineHealth,
        ListMachineChanges,
        GetInspection,
        GetChangeImpact,
        GetMachineMetrics,
        ListRecommendations,
        GetAnalysis,
        ListModules,
        ValidateStepsCapability,
        OpenChangeRequest,
        ProposePlaybook,
        ProposeRollback,
        GetChangeRequest,
        ListChangeRequests,
        WithdrawChangeRequest,
        RequestDriftCheck,
        SearchWeb,
        GetFleetHealth,
        SearchInventory,
        GetFleetConsistency,
    )
)
