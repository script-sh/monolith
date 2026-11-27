from __future__ import annotations

import secrets
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.cache import CacheUnavailableError
from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.core.logging.logger import get_logger
from src.app.domain.assistant.errors import (
    AssistantRateLimitedError,
    DictationBusyError,
    DictationRateLimitedError,
    TooManyStreamsError,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from src.app.application.common.ports.cache import Cache
    from src.app.application.common.ports.rate_limiter import RateLimiter

logger = get_logger(__name__)

_KEY: Final = "assistant:messages:user"
DICTATION_LOCK_SECONDS: Final = 120
STREAM_SLOT_SLACK_SECONDS: Final = 30
_WINDOW_SECONDS: Final = 60


class AssistantThrottle:
    def __init__(self, limiter: RateLimiter, *, limit: int) -> None:
        self._limiter = limiter
        self._limit = limit

    async def check(self, user_id: int) -> None:
        try:
            decision = await self._limiter.consume(
                f"{_KEY}:{user_id}", limit=self._limit, window_seconds=_WINDOW_SECONDS
            )
        except RateLimiterUnavailableError:
            logger.warning("Rate limiter unavailable; allowing the message unthrottled")
            return
        if not decision.allowed:
            raise AssistantRateLimitedError(decision.retry_after_seconds)


class DictationThrottle:
    def __init__(self, limiter: RateLimiter, *, limit: int) -> None:
        self._limiter = limiter
        self._limit = limit

    async def check(self, user_id: int) -> None:
        try:
            decision = await self._limiter.consume(
                f"assistant:dictation:user:{user_id}",
                limit=self._limit,
                window_seconds=_WINDOW_SECONDS,
            )
        except RateLimiterUnavailableError:
            logger.warning("Rate limiter unavailable; allowing the dictation unthrottled")
            return
        if not decision.allowed:
            raise DictationRateLimitedError(max(decision.retry_after_seconds, 1))


class DictationLocks:
    """One dictation at a time per person across every API process (B5 F7): an upload, its
    measurement and the provider call hold it, so one person cannot occupy every slot. A store
    that cannot answer lets the dictation through - the per-process slots still bound it."""

    def __init__(self, cache: Cache, *, ttl_seconds: int) -> None:
        self._cache = cache
        self._ttl = ttl_seconds

    @asynccontextmanager
    async def hold(self, user_id: int) -> AsyncIterator[None]:
        key = f"assistant:dictation:running:{user_id}"
        token = secrets.token_hex(16)
        try:
            taken = await self._cache.add(key, token, self._ttl)
        except CacheUnavailableError:
            logger.warning("Cache unavailable; the dictation runs without its per-person lock")
            yield
            return
        if not taken:
            raise DictationBusyError
        try:
            yield
        finally:
            try:
                await self._cache.delete_if(key, token)
            except CacheUnavailableError:
                logger.warning("Could not release a dictation lock; it expires on its own")


class StreamSlots:
    """At most `limit` open chat streams per person across every API process (AV-7): each one
    re-reads the table every few seconds. A Redis counter whose expiry outlives one stream, so
    a process that died holding slots gives them back on its own; a store that cannot answer
    lets the stream through uncounted."""

    def __init__(self, cache: Cache, *, limit: int, ttl_seconds: int) -> None:
        self._cache = cache
        self._limit = limit
        self._ttl = ttl_seconds

    async def take(self, user_id: int) -> bool:
        """True when a slot was counted and must be given back."""
        key = _streams_key(user_id)
        try:
            count = await self._cache.adjust(key, 1, self._ttl)
        except CacheUnavailableError:
            logger.warning("Cache unavailable; the stream opens without its per-person cap")
            return False
        if count > self._limit:
            await self.give_back(user_id)
            raise TooManyStreamsError(self._limit)
        return True

    async def give_back(self, user_id: int) -> None:
        try:
            await self._cache.adjust(_streams_key(user_id), -1, self._ttl)
        except CacheUnavailableError:
            logger.warning("Could not give a stream slot back; it expires on its own")


def _streams_key(user_id: int) -> str:
    return f"assistant:streams:{user_id}"
