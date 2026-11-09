from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.cache import CacheUnavailableError
from src.app.infrastructure.ai.usage import decimal_of

if TYPE_CHECKING:
    import uuid
    from decimal import Decimal

    from src.app.application.common.ports.cache import Cache
    from src.app.infrastructure.ai.clients import ModelSpec, Transport

logger = logging.getLogger(__name__)

HINT_SECONDS: Final = 60
FETCH_TIMEOUT_SECONDS: Final = 5.0
UNLIMITED: Final = "unlimited"


async def fetch_limit_remaining(transport: Transport, spec: ModelSpec) -> Decimal | None:
    try:
        quick = replace(spec, timeout_seconds=min(spec.timeout_seconds, FETCH_TIMEOUT_SECONDS))
        async with transport.client(quick) as client:
            response = await client.get(
                f"{spec.endpoint}/key", headers={"Authorization": f"Bearer {spec.key}"}
            )
        if response.status_code != 200:
            return None
        data = response.json().get("data") or {}
        return decimal_of(data.get("limit_remaining")) if isinstance(data, dict) else None
    except Exception:
        return None


class OpenRouterBalance:
    def __init__(self, cache: Cache, transport: Transport) -> None:
        self._cache = cache
        self._transport = transport

    async def remaining(self, provider_id: uuid.UUID, spec: ModelSpec) -> Decimal | None:
        key = f"ai:balance:{provider_id}"
        try:
            hint = await self._cache.get(key)
        except CacheUnavailableError:
            hint = None
        if hint is not None:
            return None if hint == UNLIMITED else decimal_of(hint)
        remaining = await fetch_limit_remaining(self._transport, spec)
        try:
            await self._cache.set(
                key, UNLIMITED if remaining is None else str(remaining), HINT_SECONDS
            )
        except CacheUnavailableError:
            logger.warning("ai_balance_hint_not_kept")
        return remaining
