from __future__ import annotations

import fnmatch
import posixpath
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from src.app.domain.change_requests.request import ChangeRequest

WIDE_ROLLOUT: Final = 5
RISKY_MODULES: Final = frozenset({"raw_shell", "command", "download", "user"})
WRITING_MODULES: Final = frozenset({"file", "line_in_file", "template"})
GUARDED_PATHS: Final = ("/root/.ssh", "/home/*/.ssh", "/etc/ssh", "/etc/sudoers*")
PLACEHOLDER: Final = "${"


def _guarded(path: str) -> bool:
    if PLACEHOLDER in path:
        return True
    normal = "/" + posixpath.normpath("/" + path).lstrip("/")
    for pattern in GUARDED_PATHS:
        if fnmatch.fnmatchcase(normal, pattern) or fnmatch.fnmatchcase(normal, pattern + "/*"):
            return True
    return False


def risky_step(payload: dict[str, Any]) -> bool:
    module = payload.get("module")
    if module in RISKY_MODULES:
        return True
    path = payload.get("path")
    return module in WRITING_MODULES and isinstance(path, str) and _guarded(path)


def rollout_size(request: ChangeRequest) -> int:
    return len((request.rollout or {}).get("machine_ids", []))


def confirmation_phrase(request: ChangeRequest) -> str | None:
    """What a person types to approve a high-impact request from the assistant (B5 F1c): the
    machine count for a wide rollout, else the playbook's title for a step that can hand the
    machine to someone. None when a click is enough."""
    if request.requested_for_user_id is None:
        return None
    machines = rollout_size(request)
    if machines > WIDE_ROLLOUT:
        return f"{machines} machines"
    items = request.steps.get("items", [])
    if any(isinstance(item, dict) and risky_step(item.get("payload") or {}) for item in items):
        return request.title or request.playbook_title
    return None


def confirmed(given: str | None, expected: str) -> bool:
    return (
        given is not None
        and " ".join(given.split()).casefold() == " ".join(expected.split()).casefold()
    )
