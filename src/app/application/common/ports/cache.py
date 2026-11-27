from abc import ABC, abstractmethod


class CacheUnavailableError(Exception):
    """Raised by adapters instead of a driver error, so each use case can decide whether
    losing the cache means failing closed or carrying on."""


class Cache(ABC):
    @abstractmethod
    async def get(self, key: str) -> str | None: ...

    @abstractmethod
    async def set(self, key: str, value: str, ttl_seconds: int) -> None: ...

    @abstractmethod
    async def increment(self, key: str, ttl_seconds: int) -> int:
        """Returns the new count. The TTL is applied on first write only, so a counter
        expires a fixed time after it started rather than being extended by every hit."""

    @abstractmethod
    async def adjust(self, key: str, delta: int, ttl_seconds: int) -> int:
        """Adds `delta` to a counter that never goes below zero and returns the new count. Every
        call sets the expiry again, so a counter of things that are open lives while they keep
        opening and a count leaked by a crashed process ends with it."""

    @abstractmethod
    async def ttl(self, key: str) -> int | None:
        """Seconds remaining, or None when the key is absent or has no expiry."""

    @abstractmethod
    async def delete(self, *keys: str) -> None: ...

    @abstractmethod
    async def add(self, key: str, value: str, ttl_seconds: int) -> bool:
        """Sets the key only when it is absent; True when this call set it."""

    @abstractmethod
    async def delete_if(self, key: str, value: str) -> None:
        """Deletes the key only while it still holds `value`."""
