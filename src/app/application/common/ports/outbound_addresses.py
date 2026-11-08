from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum


class AddressCheck(StrEnum):
    OK = "ok"
    NOT_HTTPS = "not_https"
    BLOCKED_ADDRESS = "blocked_address"
    UNRESOLVABLE_HOST = "unresolvable_host"
    INVALID_URL = "invalid_url"


class OutboundAddresses(ABC):
    @abstractmethod
    async def check(self, url: str) -> AddressCheck: ...
