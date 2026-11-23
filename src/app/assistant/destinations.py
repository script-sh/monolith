from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.app.assistant.ids import normalized
from src.app.assistant.links import clean_text

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

MAX_PARAM_LENGTH: Final = 200
MAX_LABEL: Final = 80
MAX_CARD_IDS: Final = 50
ID: Final = "id"
TEXT: Final = "text"
CHOICE: Final = "choice"


@dataclass(frozen=True, slots=True)
class Param:
    kind: str
    required: bool = False
    choices: frozenset[str] = frozenset()


def _id(required: bool = True) -> Param:
    return Param(ID, required)


def _choice(*values: str, required: bool = False) -> Param:
    return Param(CHOICE, required, frozenset(values))


DESTINATIONS: Final[dict[str, dict[str, Param]]] = {
    "playbooks": {"q": Param(TEXT), "tag": Param(TEXT)},
    "playbook": {
        "playbook_id": _id(),
        "tab": _choice("steps", "script", "versions", "machines", "activity", "run", "settings"),
    },
    "version": {"playbook_id": _id(), "version_id": _id()},
    "compare": {"playbook_id": _id(), "base_version_id": _id(), "head_version_id": _id()},
    "new_playbook": {},
    "fleet": {
        "selector": Param(TEXT),
        "status": Param(TEXT),
        "q": Param(TEXT),
        "playbook_id": _id(False),
    },
    "machine": {"machine_id": _id(), "tab": _choice("overview", "packages", "services", "jobs")},
    "requests": {"state": Param(TEXT)},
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


class RefusedError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _text(name: str, value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_PARAM_LENGTH:
        raise RefusedError("invalid_params", f"{name} must be a short text")
    return value


def _identifier(name: str, value: object, seen: Collection[str]) -> str:
    parsed = normalized(value)
    if parsed is None:
        raise RefusedError("invalid_params", f"{name} must be an id")
    if parsed not in seen:
        raise RefusedError("id_not_seen", f"{name} was not returned by any tool in this chat")
    return parsed


def _checked(name: str, param: Param, value: object, seen: Collection[str]) -> str:
    if param.kind == ID:
        return _identifier(name, value, seen)
    text = _text(name, value)
    if param.kind == CHOICE:
        if text not in param.choices:
            raise RefusedError("invalid_params", f"{name} is not one of {sorted(param.choices)}")
        return text
    return clean_text(text)


FOCUS: Final[dict[str, dict[str, tuple[str | None, ...]]]] = {
    "account_settings": {
        "username": (None,),
        "sign_in_methods": (None,),
    },
    "workspace_settings": {
        "rename": ("general",),
        "pending_approvals": ("policy",),
        "policy": ("policy",),
        "network_rules": ("policy",),
        "notifications": ("notifications",),
        "activity": ("activity",),
    },
    "playbook": {
        "steps": ("steps",),
        "explain": ("steps",),
        "safety_review": ("steps",),
        "run_command": ("run",),
        "dispatch": ("run",),
        "link": ("run",),
        "rename": ("settings",),
        "tags": ("settings",),
        "listing": ("settings",),
        "move": ("settings",),
    },
    "machine": {
        "playbooks": (None, "overview"),
        "system": (None, "overview"),
        "packages": ("packages",),
        "services": ("services",),
    },
}


SETTINGS_DESTINATIONS: Final = frozenset({"workspace_settings", "account_settings", "operator"})
SETTINGS_TAB: Final = "settings"


def runs_itself(destination: str, checked: dict[str, str]) -> bool:
    if destination in SETTINGS_DESTINATIONS:
        return False
    return not (destination == "playbook" and checked.get("tab") == SETTINGS_TAB)


def focus_guide() -> str:
    return "; ".join(f"{destination}: {', '.join(keys)}" for destination, keys in FOCUS.items())


def _focused(destination: str, focus: object, checked: dict[str, str]) -> str:
    sections = FOCUS.get(destination, {})
    if not isinstance(focus, str) or focus not in sections:
        raise RefusedError(
            "invalid_params", f"focus for {destination} is one of {sorted(sections)}"
        )
    tabs = sections[focus]
    tab = checked.get("tab")
    if tab is None and None not in tabs:
        checked["tab"] = next(t for t in tabs if t is not None)
    elif tab is not None and tab not in tabs:
        raise RefusedError("invalid_params", f"{focus} is not on the {tab} tab")
    return focus


def navigation(
    destination: object,
    params: object,
    label: object,
    seen: Collection[str],
    focus: object = None,
) -> dict[str, Any]:
    if not isinstance(destination, str) or destination not in DESTINATIONS:
        raise RefusedError("unknown_destination", "that destination does not exist")
    given = {} if params is None else params
    if not isinstance(given, dict):
        raise RefusedError("invalid_params", "params must be an object")
    allowed = DESTINATIONS[destination]
    checked: dict[str, str] = {}
    for name, value in given.items():
        param = allowed.get(name)
        if param is None:
            raise RefusedError("invalid_params", f"{destination} takes no {name}")
        checked[name] = _checked(name, param, value, seen)
    focused = None if focus is None else _focused(destination, focus, checked)
    for name, param in allowed.items():
        if param.required and name not in checked:
            raise RefusedError("invalid_params", f"{destination} needs {name}")
    shown = clean_text(_text("label", label)).strip()[:MAX_LABEL]
    if not shown:
        raise RefusedError("invalid_params", "label must be a short text")
    body: dict[str, Any] = {
        "schema": 1,
        "destination": destination,
        "params": checked,
        "label": shown,
        "auto": runs_itself(destination, checked),
    }
    if focused is not None:
        body["focus"] = focused
    return body


@dataclass(frozen=True, slots=True)
class Variant:
    required: Mapping[str, str]
    optional: Mapping[str, str] | None = None


CARDS: Final[dict[str, tuple[Variant, ...]]] = {
    "machines": (Variant({"machine_ids": "ids"}), Variant({"selector": "text"})),
    "playbook": (Variant({"playbook_id": "id"}),),
    "version": (Variant({"version_id": "id"}),),
    "diff": (
        Variant({"base_version_id": "id", "head_version_id": "id"}),
        Variant({"change_request_id": "id"}),
    ),
    "stats": (Variant({"playbook_id": "id"}, {"days": "days"}),),
    "jobs": (
        Variant({"machine_id": "id"}),
        Variant({"change_request_id": "id"}),
        Variant({"playbook_id": "id"}),
        Variant({"job_ids": "ids"}),
    ),
    "change_request": (Variant({"change_request_id": "id"}),),
}


def _card_value(name: str, kind: str, value: object, seen: Collection[str]) -> Any:
    if kind == "id":
        return _identifier(name, value, seen)
    if kind == "ids":
        if not isinstance(value, list) or not value or len(value) > MAX_CARD_IDS:
            raise RefusedError("invalid_card", f"{name} must be a short list of ids")
        return [_identifier(name, item, seen) for item in value]
    if kind == "days":
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 90:
            raise RefusedError("invalid_card", "days must be 1 to 90")
        return value
    return clean_text(_text(name, value))


def card(kind: object, params: object, seen: Collection[str]) -> dict[str, Any]:
    if not isinstance(kind, str) or kind not in CARDS:
        raise RefusedError("invalid_card", f"card kinds are {sorted(CARDS)}")
    if not isinstance(params, dict):
        raise RefusedError("invalid_card", "params must be an object")
    for variant in CARDS[kind]:
        optional = variant.optional or {}
        if set(variant.required) <= set(params) and set(params) <= set(variant.required) | set(
            optional
        ):
            kinds = {**variant.required, **optional}
            checked = {
                name: _card_value(name, kinds[name], value, seen) for name, value in params.items()
            }
            return {"schema": 1, "card": kind, "params": checked}
    raise RefusedError("invalid_card", f"{kind} does not take those params")
