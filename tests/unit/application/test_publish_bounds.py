"""What keeps one publish from occupying a worker: the script the gate parses is bounded, the
parse runs off the event loop, and a person's publishes are rationed.

bashlex costs about 7 microseconds a byte and runs in pure Python, so run on the loop it froze
every other request of that worker, `/pull` included, for as long as the parse took.
"""

from __future__ import annotations

import threading
import uuid

import pytest

from src.app.application.common.ports.rate_limiter import (
    RateLimitDecision,
    RateLimiter,
    RateLimiterUnavailableError,
)
from src.app.application.common.ports.script_checker import ScriptChecker, ScriptFinding
from src.app.application.common.throttle_key import throttle_address
from src.app.application.playbooks.services import gate as gate_module
from src.app.application.playbooks.services.gate import MAX_SCRIPT_BYTES, PublishGate
from src.app.application.playbooks.services.publish_throttle import PublishThrottle
from src.app.core.errors.base import TooManyRequestsError
from src.app.domain.playbooks.errors.gate_errors import GateFailedError
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import RawShellPayload, StepPayload
from src.app.domain.steps.value_objects.step_hash import StepHash
from src.app.domain.users.value_objects.user_id import UserId


class QuietChecker(ScriptChecker):
    def __init__(self) -> None:
        self.calls = 0

    async def check(self, fragments: object) -> list[ScriptFinding]:
        self.calls += 1
        return []

    async def version(self) -> str:
        return "0.10.0"


async def run_gate(checker: ScriptChecker, *scripts: str) -> tuple[str, str]:
    payloads: list[StepPayload] = [RawShellPayload(module="raw_shell", script=s) for s in scripts]
    steps = [
        (VersionStep(index=i, step_hash=StepHash(f"{i:064x}"), context=StepContext()), payload)
        for i, payload in enumerate(payloads)
    ]
    return await PublishGate(checker).compile_and_check(
        version_id=VersionId(uuid.UUID(int=1)),
        version_number=1,
        targets=Targets.of([OsTarget.UBUNTU]),
        version_context=StepContext(),
        steps=steps,
    )


async def test_a_script_past_the_bound_is_refused_before_anything_parses_or_spawns() -> None:
    """The bound is what limits the parse's cost, so it has to hold before the parse - and before
    the shellcheck processes, which are the other thing a large publish would occupy."""
    checker = QuietChecker()
    line = "echo " + "x" * 60 + "\n"
    big = line * (60_000 // len(line))

    with pytest.raises(GateFailedError) as refused:
        await run_gate(checker, *([big] * (MAX_SCRIPT_BYTES // len(big) + 2)))

    assert [field.code for field in refused.value.fields] == ["compiled_script_too_large"]
    assert checker.calls == 0


async def test_the_parse_does_not_run_on_the_event_loop_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[int] = []
    real = gate_module._parse_shell

    def spy(script: str) -> None:
        seen.append(threading.get_ident())
        real(script)

    monkeypatch.setattr(gate_module, "_parse_shell", spy)

    await run_gate(QuietChecker(), "echo hi")

    assert seen
    assert threading.get_ident() not in seen


class Limiter(RateLimiter):
    def __init__(self, *, allowed: bool = True, broken: bool = False) -> None:
        self.allowed = allowed
        self.broken = broken
        self.keys: list[str] = []

    async def consume(self, key: str, *, limit: int, window_seconds: int) -> RateLimitDecision:
        if self.broken:
            raise RateLimiterUnavailableError("redis is down")
        self.keys.append(key)
        return RateLimitDecision(allowed=self.allowed, retry_after_seconds=17)

    async def usage(self, key: str, *, window_seconds: int) -> int:
        return len(self.keys)


async def test_publishing_over_the_limit_is_refused_with_a_retry_delay() -> None:
    throttle = PublishThrottle(Limiter(allowed=False), limit=30, window_seconds=600)

    with pytest.raises(TooManyRequestsError) as refused:
        await throttle.check(UserId(7))

    assert refused.value.retry_after_seconds == 17


async def test_a_limiter_outage_does_not_stop_somebody_saving_their_work() -> None:
    throttle = PublishThrottle(Limiter(broken=True), limit=30, window_seconds=600)

    await throttle.check(UserId(7))


@pytest.mark.parametrize(
    ("address", "key"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2:aaaa:bbbb:cccc:dddd", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:1111:2222:3333:4444", "2001:db8:1:2::/64"),
        ("2001:db8:1:3::1", "2001:db8:1:3::/64"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
    ],
)
def test_an_ipv6_client_is_limited_by_its_slash_64_and_an_ipv4_one_by_its_address(
    address: str, key: str
) -> None:
    """Two addresses of one /64 sharing a bucket is the point: a host owns the whole prefix, so a
    per-address bucket would give it 2^64 of them."""
    assert throttle_address(address) == key
