from __future__ import annotations

import hashlib
import json
import secrets
from typing import TYPE_CHECKING, Any, Final

from redis.exceptions import RedisError

from src.app.application.common.ports.oauth_flows import (
    OAuthFlow,
    OAuthFlows,
    OAuthFlowUnavailableError,
    OAuthIntent,
)
from src.app.domain.users.identities.identity import Provider

if TYPE_CHECKING:
    from redis.asyncio import Redis

_KEY: Final = "oauth:flow:{}"
_STATE_BYTES: Final = 32


def _key(state: str) -> str:
    return _KEY.format(hashlib.sha256(state.encode()).hexdigest())


class RedisOAuthFlows(OAuthFlows):
    def __init__(self, client: Redis) -> None:
        self._client = client

    async def begin(self, flow: OAuthFlow, ttl_seconds: int) -> str:
        state = secrets.token_urlsafe(_STATE_BYTES)
        value = json.dumps(
            {
                "provider": flow.provider.value,
                "intent": flow.intent.value,
                "verifier": flow.code_verifier,
                "user_id": flow.user_id,
            }
        )
        try:
            await self._client.set(_key(state), value, ex=ttl_seconds)
        except RedisError as exc:
            raise OAuthFlowUnavailableError(str(exc)) from exc
        return state

    async def take(self, state: str) -> OAuthFlow | None:
        try:
            raw: Any = await self._client.getdel(_key(state))
        except RedisError as exc:
            raise OAuthFlowUnavailableError(str(exc)) from exc
        if raw is None:
            return None
        stored = json.loads(raw)
        return OAuthFlow(
            provider=Provider(stored["provider"]),
            intent=OAuthIntent(stored["intent"]),
            code_verifier=stored["verifier"],
            user_id=stored["user_id"],
        )
