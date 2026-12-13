from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from src.app.domain.assistant.errors import ModeUnavailableError, TargetsNeedPlaybookError


class ChatMode(StrEnum):
    ASK = "ask"
    PLAYBOOK = "playbook"
    NORMAL = "normal"
    AUTO = "auto"


OFFERED_MODES: Final = (ChatMode.ASK, ChatMode.PLAYBOOK, ChatMode.NORMAL)
VIEWER_MODES: Final = (ChatMode.ASK, ChatMode.NORMAL)
TARGET_ORDER: Final = ("ubuntu", "debian", "alpine")


@dataclass(frozen=True, slots=True)
class ChatChoice:
    mode: ChatMode = ChatMode.NORMAL
    targets: tuple[str, ...] | None = None

    def to_body(self) -> dict[str, Any]:
        body: dict[str, Any] = {"mode": self.mode.value}
        if self.targets is not None:
            body["targets"] = list(self.targets)
        return body


NORMAL: Final = ChatChoice()


def leased_mode(raw: object) -> ChatMode:
    try:
        return ChatMode(str(raw))
    except ValueError:
        return ChatMode.ASK


def checked_choice(mode: ChatMode, targets: tuple[str, ...] | None) -> ChatChoice:
    if mode is ChatMode.AUTO:
        raise ModeUnavailableError
    if targets is None:
        return ChatChoice(mode)
    if mode is not ChatMode.PLAYBOOK:
        raise TargetsNeedPlaybookError
    return ChatChoice(mode, tuple(name for name in TARGET_ORDER if name in targets))
