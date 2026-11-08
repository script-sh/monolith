from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Completion:
    refusal: str | None
    document: dict[str, Any]


def text(document: dict[str, Any], key: str) -> str:
    value = document.get(key)
    return value if isinstance(value, str) else ""


def texts(document: dict[str, Any], key: str) -> tuple[str, ...]:
    value = document.get(key)
    return tuple(item for item in value if isinstance(item, str)) if isinstance(value, list) else ()


def integer(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def refusal_of(completion: Completion) -> str | None:
    if completion.refusal:
        return completion.refusal
    stated = completion.document.get("refusal")
    return stated if isinstance(stated, str) and stated.strip() else None
