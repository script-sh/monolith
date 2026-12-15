from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

PROMPTS: Final = Path(__file__).resolve().parent / "prompts"
SUPERVISOR: Final = "supervisor"
LOCAL_TOOLS: Final = frozenset({"show", "navigate", "chart", "table"})
MAX_CAPABILITIES: Final = 14


@dataclass(frozen=True, slots=True)
class Specialist:
    name: str
    summary: str
    prompt: str
    capabilities: tuple[str, ...]
    local_tools: tuple[str, ...]


ROSTER: Final = (
    Specialist(
        name="navigator",
        summary="finds a playbook, machine or request and opens its page for the person",
        prompt="navigator.md",
        capabilities=(
            "list_playbooks",
            "get_playbook",
            "list_versions",
            "list_machines",
            "get_machine",
            "list_change_requests",
            "get_change_request",
        ),
        local_tools=("navigate", "show"),
    ),
    Specialist(
        name="playbooks",
        summary="drafts, refines, checks, explains and proposes playbooks and their changes",
        prompt="playbooks.md",
        capabilities=(
            "list_modules",
            "get_playbook",
            "get_version",
            "list_versions",
            "generate_steps",
            "validate_steps",
            "explain_version",
            "propose_playbook",
            "open_change_request",
            "propose_rollback",
            "withdraw_change_request",
            "list_change_requests",
            "get_change_request",
            "search_web",
        ),
        local_tools=("show",),
    ),
    Specialist(
        name="fleet",
        summary=(
            "machines: health, CPU, memory and disk metrics, what changed on a machine and "
            "its impact before and after, recommendations, jobs, drift checks and rollouts"
        ),
        prompt="fleet.md",
        capabilities=(
            "list_machines",
            "get_machine",
            "list_playbook_machines",
            "list_jobs",
            "get_job",
            "get_machine_health",
            "list_machine_changes",
            "get_inspection",
            "get_change_impact",
            "get_machine_metrics",
            "list_recommendations",
            "request_drift_check",
            "list_change_requests",
            "get_change_request",
        ),
        local_tools=("show", "chart", "table"),
    ),
    Specialist(
        name="overview",
        summary=(
            "the whole fleet at once: overall health and the worst machines, which machines "
            "have a package or container, and which packages differ between machines of a role"
        ),
        prompt="overview.md",
        capabilities=(
            "get_fleet_health",
            "search_inventory",
            "get_fleet_consistency",
            "list_machines",
            "get_machine_health",
            "list_recommendations",
        ),
        local_tools=("show", "chart", "table"),
    ),
    Specialist(
        name="insights",
        summary="usage, safety findings and vulnerabilities of playbooks",
        prompt="insights.md",
        capabilities=(
            "list_playbooks",
            "get_playbook",
            "get_version",
            "list_versions",
            "get_playbook_stats",
            "get_analysis",
            "list_vulnerabilities",
            "explain_version",
        ),
        local_tools=("show", "chart", "table"),
    ),
)

Roster = tuple[Specialist, ...]


def names(roster: Roster) -> tuple[str, ...]:
    return tuple(entry.name for entry in roster)


def prompt_of(entry: Specialist) -> str:
    return (PROMPTS / entry.prompt).read_text()


def supervisor_prompt(roster: Roster) -> str:
    lines = "\n".join(f"- {entry.name}: {entry.summary}" for entry in roster)
    return (PROMPTS / "supervisor.md").read_text().replace("{roster}", lines)
