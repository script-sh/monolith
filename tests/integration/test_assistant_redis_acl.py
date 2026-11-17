from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from redis import Redis
from redis.exceptions import NoPermissionError
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from src.app.application.common.ports.event_bus import Signal
from src.app.infrastructure.cache.redis_rate_limiter import RedisRateLimiter
from src.app.infrastructure.messaging.redis_event_bus import RedisEventBus

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.integration

SCRIPT = Path(__file__).resolve().parents[2] / "docker" / "redis" / "entrypoint.sh"
DEFAULT_PASSWORD = "default-password-0123456789abcdef"
ASSISTANT_PASSWORD = "assistant-password-0123456789abcd"


@pytest.fixture(scope="module")
def acl_redis(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[DockerContainer, int]]:
    secrets = tmp_path_factory.mktemp("redis-secrets")
    (secrets / "redis_password").write_text(DEFAULT_PASSWORD)
    (secrets / "redis_assistant_password").write_text(ASSISTANT_PASSWORD)
    container = (
        DockerContainer("redis:8-alpine")
        .with_exposed_ports(6379)
        .with_volume_mapping(str(SCRIPT), "/usr/local/bin/redis-acl-entrypoint.sh", "ro")
        .with_volume_mapping(str(secrets), "/run/secrets", "ro")
        .with_kwargs(entrypoint=["/bin/sh", "/usr/local/bin/redis-acl-entrypoint.sh"])
        .waiting_for(LogMessageWaitStrategy("Ready to accept connections"))
    )
    with container:
        yield container, int(container.get_exposed_port(6379))


def client(port: int, username: str | None = None, password: str | None = None) -> Redis:
    return Redis(
        host="localhost", port=port, decode_responses=True, username=username, password=password
    )


def test_the_assistant_user_may_publish_and_subscribe_on_signals_and_nothing_else(
    acl_redis: tuple[DockerContainer, int],
) -> None:
    _, port = acl_redis
    default = client(port, password=DEFAULT_PASSWORD)
    default.set("ai:allowance:7:20261117", "250000")
    assistant = client(port, username="assistant", password=ASSISTANT_PASSWORD)

    assert assistant.publish("scriptsh:signal:assistant", "1") == 0
    untyped: Any = assistant
    pubsub: Any = untyped.pubsub()
    pubsub.subscribe("scriptsh:signal:assistant")
    assert pubsub.get_message(timeout=2)["type"] == "subscribe"
    with pytest.raises(NoPermissionError):
        assistant.get("ai:allowance:7:20261117")
    with pytest.raises(NoPermissionError):
        assistant.delete("ai:allowance:7:20261117")
    with pytest.raises(NoPermissionError):
        assistant.set("x", "1")
    with pytest.raises(NoPermissionError):
        assistant.publish("scriptsh:other:channel", "1")
    with pytest.raises(NoPermissionError):
        assistant.eval("return 1", 0)
    assert default.get("ai:allowance:7:20261117") == "250000"


@pytest.mark.asyncio
async def test_the_default_user_keeps_serving_the_api_and_the_healthcheck(
    acl_redis: tuple[DockerContainer, int],
) -> None:
    from redis.asyncio import Redis as AsyncRedis

    container, port = acl_redis
    pinged = container.exec(["redis-cli", "-a", DEFAULT_PASSWORD, "ping"])
    api = AsyncRedis(host="localhost", port=port, password=DEFAULT_PASSWORD)
    bus = RedisEventBus(api)
    limiter = RedisRateLimiter(api)

    waiting = asyncio.create_task(bus.wait([Signal.ASSISTANT], timeout=3))
    await asyncio.sleep(0.5)
    await bus.publish(Signal.ASSISTANT)
    woken = await waiting
    decision = await limiter.consume("rl:test", limit=2, window_seconds=60)
    await bus.close()
    await api.aclose()

    assert b"PONG" in pinged.output
    assert woken is True
    assert decision.allowed is True


def test_a_wrong_password_is_refused_for_both_users(acl_redis: tuple[DockerContainer, int]) -> None:
    from redis.exceptions import AuthenticationError

    _, port = acl_redis

    with pytest.raises(AuthenticationError):
        client(port, username="assistant", password="wrong").ping()
    with pytest.raises(AuthenticationError):
        client(port, password="wrong").ping()
