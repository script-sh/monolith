from __future__ import annotations

from dishka import Scope

from src.app.core.di.providers import AppProvider, RequestProvider
from src.app.infrastructure.blobs.blob_lru import BlobLru

PROCESS_WIDE = {
    "AccessRevoker",
    "AccountMailer",
    "AsyncEngine",
    "AuthThrottle",
    "BlobLru",
    "BlobSweep",
    "Cache",
    "DictationSlots",
    "EmailSender",
    "EventBus",
    "FakeTranscriber",
    "IdentityProviders",
    "LiveSamples",
    "LoginCodeMailer",
    "LoginCodes",
    "MfaChallenges",
    "OAuthFlows",
    "OneTimeTokens",
    "OpenAiTranscriber",
    "PasswordHasher",
    "PullAllowance",
    "PullAudit",
    "PullCounter",
    "RateLimiter",
    "Redis",
    "ScriptChecker",
    "ScriptSigner",
    "SecretBox",
    "TaskStore",
    "TokenDenylist",
    "TokenService",
    "TokenUsage",
    "VulnerabilityDatabase",
    "WebSearch",
    "WebhookSender",
    "async_sessionmaker",
}


def test_the_least_recently_used_blob_is_evicted_first() -> None:
    lru = BlobLru(capacity_bytes=80)
    lru.put("a", b"a" * 10)
    lru.put("b", b"b" * 10)
    lru.get("a")
    for name in "cdefghi":
        lru.put(name, name.encode() * 10)

    assert lru.get("a") == b"a" * 10
    assert lru.get("b") is None
    assert lru.size <= 80


def test_a_blob_over_an_eighth_of_the_cap_is_never_held() -> None:
    lru = BlobLru(capacity_bytes=80)
    lru.put("big", b"x" * 11)

    assert (lru.get("big"), lru.size) == (None, 0)


def test_every_process_wide_dependency_is_a_cache_a_client_or_configuration() -> None:
    """SPEED_AND_SIGHT_SPEC SS10: with several API processes, a new process-wide object that
    holds state is wrong in every process but one. Adding one here is a decision, not a habit."""
    process_wide = {
        getattr(factory.provides.type_hint, "__name__", str(factory.provides.type_hint))
        for provider in (AppProvider, RequestProvider)
        for factory in provider().factories
        if factory.scope == Scope.APP
    }

    assert process_wide == PROCESS_WIDE
