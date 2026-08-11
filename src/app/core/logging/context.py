from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Final

NO_REQUEST: Final = "-"

_request_id: ContextVar[str] = ContextVar("request_id", default=NO_REQUEST)


def current_request_id() -> str:
    return _request_id.get()


def bind_request_id(request_id: str) -> Token[str]:
    return _request_id.set(request_id)


def unbind_request_id(token: Token[str]) -> None:
    return _request_id.reset(token)
