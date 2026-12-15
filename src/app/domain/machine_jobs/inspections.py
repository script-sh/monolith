"""What an inspection may ask the agent (`MACHINE_INSIGHT_PLAN` 11.2).

The params are completed with their defaults here, because the signature covers the exact bytes the
agent receives: a default left to the agent would be an unsigned decision.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Final

from src.app.domain.machine_jobs.errors import InvalidJobParamsError

if TYPE_CHECKING:
    from collections.abc import Mapping

INSPECTIONS: Final = ("top_processes", "process_tree", "service_log", "disk_usage", "connections")
PRIVATE_INSPECTIONS: Final = frozenset({"service_log"})

_UNIT: Final = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9@._:-]{0,254}$")
_PRIORITIES: Final = ("err", "warning", "info")
MAX_PROCESSES: Final = 30
MAX_LOG_LINES: Final = 500
MAX_DEPTH: Final = 3


def _allowed(params: Mapping[str, Any], names: set[str]) -> None:
    extra = sorted(set(params) - names)
    if extra:
        raise InvalidJobParamsError(f"Unknown parameters: {', '.join(extra)}.")


def _integer(params: Mapping[str, Any], name: str, default: int, low: int, high: int) -> int:
    value = params.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise InvalidJobParamsError(f"{name} is a whole number from {low} to {high}.")
    return value


def _top_processes(params: Mapping[str, Any], _facts: Mapping[str, Any] | None) -> dict[str, Any]:
    _allowed(params, {"sort", "limit"})
    order = params.get("sort", "cpu")
    if order not in ("cpu", "memory"):
        raise InvalidJobParamsError("sort is cpu or memory.")
    return {"sort": order, "limit": _integer(params, "limit", 10, 1, MAX_PROCESSES)}


def _process_tree(params: Mapping[str, Any], _facts: Mapping[str, Any] | None) -> dict[str, Any]:
    _allowed(params, set())
    return {}


def _service_log(params: Mapping[str, Any], facts: Mapping[str, Any] | None) -> dict[str, Any]:
    _allowed(params, {"unit", "lines", "priority"})
    unit = params.get("unit")
    if not isinstance(unit, str) or not _UNIT.match(unit):
        raise InvalidJobParamsError("unit is the name of a systemd unit.")
    priority = params.get("priority", "warning")
    if priority not in _PRIORITIES:
        raise InvalidJobParamsError("priority is err, warning or info.")
    known = {
        item["name"]
        for item in (facts or {}).get("services", [])
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    if not known:
        raise InvalidJobParamsError("The machine has not reported its services yet.")
    if unit.removesuffix(".service") not in {name.removesuffix(".service") for name in known}:
        raise InvalidJobParamsError("The machine has no such service.")
    return {
        "unit": unit,
        "lines": _integer(params, "lines", 100, 1, MAX_LOG_LINES),
        "priority": priority,
    }


def _disk_usage(params: Mapping[str, Any], facts: Mapping[str, Any] | None) -> dict[str, Any]:
    _allowed(params, {"path", "depth"})
    path = params.get("path")
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or "\x00" in path
        or ".." in path.split("/")
        or "//" in path
        or (len(path) > 1 and path.endswith("/"))
    ):
        raise InvalidJobParamsError("path is absolute and clean, without .. or a trailing slash.")
    mounts = [
        disk["mount"]
        for disk in (facts or {}).get("disks", [])
        if isinstance(disk, dict) and isinstance(disk.get("mount"), str)
    ]
    if not mounts:
        raise InvalidJobParamsError("The machine has not reported its disks yet.")
    if not any(m == "/" or path == m or path.startswith(m + "/") for m in mounts):
        raise InvalidJobParamsError("path is not on a disk the machine reported.")
    return {"path": path, "depth": _integer(params, "depth", 2, 1, MAX_DEPTH)}


def _connections(params: Mapping[str, Any], _facts: Mapping[str, Any] | None) -> dict[str, Any]:
    _allowed(params, set())
    return {}


_VALIDATORS: Final = {
    "connections": _connections,
    "top_processes": _top_processes,
    "process_tree": _process_tree,
    "service_log": _service_log,
    "disk_usage": _disk_usage,
}


def complete(
    inspection: str, params: Mapping[str, Any], facts: Mapping[str, Any] | None
) -> dict[str, Any]:
    validator = _VALIDATORS.get(inspection)
    if validator is None:
        raise InvalidJobParamsError(f"Unknown inspection: {inspection}.")
    return {"inspection": inspection, **validator(params, facts)}
