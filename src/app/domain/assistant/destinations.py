from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Final

from src.app.domain.assistant.errors import InvalidContextError

MAX_PARAM_LENGTH: Final = 200


@dataclass(frozen=True, slots=True)
class Param:
    kind: str
    required: bool = False
    choices: frozenset[str] = frozenset()


_ID: Final = "id"
_TEXT: Final = "text"
_CHOICE: Final = "choice"


def _id(required: bool = True) -> Param:
    return Param(_ID, required)


def _text() -> Param:
    return Param(_TEXT)


def _choice(*values: str, required: bool = False) -> Param:
    return Param(_CHOICE, required, frozenset(values))


DESTINATIONS: Final[dict[str, dict[str, Param]]] = {
    "playbooks": {"q": _text(), "tag": _text()},
    "playbook": {
        "playbook_id": _id(),
        "tab": _choice("steps", "script", "versions", "machines", "activity", "run", "settings"),
    },
    "version": {"playbook_id": _id(), "version_id": _id()},
    "compare": {
        "playbook_id": _id(),
        "base_version_id": _id(),
        "head_version_id": _id(),
    },
    "new_playbook": {},
    "fleet": {"selector": _text(), "status": _text(), "q": _text(), "playbook_id": _id(False)},
    "machine": {"machine_id": _id(), "tab": _choice("overview", "packages", "services", "jobs")},
    "requests": {"state": _text()},
    "request": {"change_request_id": _id()},
    "workspace_settings": {
        "tab": _choice(
            "members",
            "general",
            "machines",
            "operators",
            "policy",
            "notifications",
            "ai",
            "activity",
            required=True,
        )
    },
    "operator": {"operator_id": _id()},
    "account_settings": {},
}


def validated_context(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    unknown = set(raw) - {"destination", "params"}
    if unknown:
        raise InvalidContextError(f"unknown fields {sorted(unknown)}")
    destination = raw.get("destination")
    if not isinstance(destination, str) or destination not in DESTINATIONS:
        raise InvalidContextError("unknown destination")
    given = raw.get("params") or {}
    if not isinstance(given, dict):
        raise InvalidContextError("params must be an object")
    allowed = DESTINATIONS[destination]
    params: dict[str, str] = {}
    for name, value in given.items():
        param = allowed.get(name)
        if param is None:
            raise InvalidContextError(f"{destination} takes no {name}")
        params[name] = _checked(name, param, value)
    for name, param in allowed.items():
        if param.required and name not in params:
            raise InvalidContextError(f"{destination} needs {name}")
    return {"destination": destination, "params": params}


def _checked(name: str, param: Param, value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_PARAM_LENGTH:
        raise InvalidContextError(f"{name} must be a short text")
    if param.kind == _ID:
        try:
            return str(uuid.UUID(value))
        except ValueError as invalid:
            raise InvalidContextError(f"{name} must be an id") from invalid
    if param.kind == _CHOICE and value not in param.choices:
        raise InvalidContextError(f"{name} is not one of {sorted(param.choices)}")
    return value
