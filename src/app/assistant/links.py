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
# Linear. The old pattern, `[^)\s]*` followed by `[^)]*`, matched the same run in every possible
# split, and `[](a` repeated was cubic (15 s for 8 KB). Here the target stops at whitespace, the
# title needs that whitespace to begin, and every group is bounded, so a start position costs a
# constant. The closing parenthesis is optional on purpose: a link whose title outgrows the bound
# is still neutralised at its target rather than left whole.
_MARKDOWN: Final = re.compile(r"!?\[([^\]]{0,300})\]\(\s*([^\s)]{0,500})(?:\s[^)]{0,200})?\)?")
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
