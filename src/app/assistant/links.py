from __future__ import annotations

import re
from typing import Final

REMOVED: Final = "[link removed]"
_ID: Final = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_TAIL: Final = r"(?:\?[A-Za-z0-9_=&.,%:-]*)?"
ROUTES: Final = (
    re.compile(rf"^/{_TAIL}$"),
    re.compile(rf"^/playbooks/new{_TAIL}$"),
    re.compile(rf"^/playbooks/{_ID}(?:/(?:versions/{_ID}|compare|[a-z-]+))?{_TAIL}$"),
    re.compile(rf"^/fleet{_TAIL}$"),
    re.compile(rf"^/fleet/{_ID}{_TAIL}$"),
    re.compile(rf"^/requests{_TAIL}$"),
    re.compile(rf"^/requests/{_ID}{_TAIL}$"),
    re.compile(rf"^/workspaces/{_ID}{_TAIL}$"),
    re.compile(rf"^/workspaces/{_ID}/operators/{_ID}{_TAIL}$"),
    re.compile(rf"^/settings{_TAIL}$"),
)
_MARKDOWN: Final = re.compile(r"!?\[([^\]]*)\]\(\s*([^)\s]*)[^)]*\)")
_ABSOLUTE: Final = re.compile(
    r"(?:\b[A-Za-z][A-Za-z0-9+.-]*://\S+|\bwww\.\S+|(?<!\S)//\S+|\b[Jj]avascript:\S+|\b[Dd]ata:\S+)"
)


def allowed_relative(target: str) -> bool:
    return any(route.match(target) for route in ROUTES)


def _markdown(found: re.Match[str]) -> str:
    target = found.group(2)
    if target.startswith("/") and not target.startswith("//") and allowed_relative(target):
        return found.group(0).removeprefix("!")
    return REMOVED


def clean_text(text: str) -> str:
    return _ABSOLUTE.sub(REMOVED, _MARKDOWN.sub(_markdown, text))
