"""In-memory doubles, so the use-case tests exercise policy rather than SQL.

The refresh-token fake reproduces the one behaviour the real repository is relied on
for: revoke() reports whether *this* call performed the revocation.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.ports.advisory_lock import AdvisoryLock
from src.app.application.common.ports.cache import Cache, CacheUnavailableError
from src.app.application.common.ports.password_hasher import PasswordHasher
from src.app.application.common.ports.rate_limiter import (
    RateLimitDecision,
    RateLimiter,
    RateLimiterUnavailableError,
)
from src.app.application.common.ports.token_denylist import (
    TokenDenylist,
    TokenDenylistUnavailableError,
)
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.domain.users.errors.user_errors import (
    EmailAlreadyTakenError,
    UsernameAlreadyTakenError,
    UserNotFoundError,
)
from src.app.domain.users.identities.identity import IdentityRepository, LinkedIdentity, Provider
from src.app.domain.users.repositories.api_token_repository import ApiTokenRepository
from src.app.domain.users.repositories.refresh_token_repository import RefreshTokenRepository
from src.app.domain.users.repositories.user_repository import UserRepository
from src.app.domain.users.value_objects.password import PasswordHash
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.application.common.ports.unit_of_work import AfterCommit
    from src.app.domain.users.entities.api_token import ApiToken
    from src.app.domain.users.entities.refresh_token import RefreshToken
    from src.app.domain.users.entities.user import User
    from src.app.domain.users.value_objects.email import Email
    from src.app.domain.users.value_objects.password import RawPassword
    from src.app.domain.users.value_objects.revocation_reason import RevocationReason
    from src.app.domain.users.value_objects.token_jti import TokenJti
    from src.app.domain.users.value_objects.username import Username


class FakeUserRepository(UserRepository):
    def __init__(self) -> None:
        self.rows: list[User] = []
        self.retired: set[str] = set()
        self.retired_skeletons: set[str] = set()
        self.updates = 0
        self._next_id = 1

    async def get_by_id(self, user_id: UserId) -> User | None:
        return next(
            (u for u in self.rows if u.id == user_id and u.deleted_at is None),
            None,
        )

    async def get_by_email(self, email: Email) -> User | None:
        return next(
            (u for u in self.rows if u.email == email and u.deleted_at is None),
            None,
        )

    async def email_exists(self, email: Email) -> bool:
        return any(u.email == email for u in self.rows)

    async def username_exists(self, username: Username) -> bool:
        return any(u.username == username for u in self.rows)

    async def get_by_username(self, username: Username) -> User | None:
        return next(
            (u for u in self.rows if u.username == username and u.deleted_at is None),
            None,
        )

    async def find_deactivated_by_email(self, email: Email) -> User | None:
        return next(
            (u for u in self.rows if u.email == email and u.deleted_at is not None),
            None,
        )

    async def find_deactivated_by_id(self, user_id: UserId) -> User | None:
        return next(
            (u for u in self.rows if u.id == user_id and u.deleted_at is not None),
            None,
        )

    async def username_retired(self, username: Username) -> bool:
        return username.value in self.retired

    async def confusable_exists(self, username: Username) -> bool:
        skeletons = {u.username.skeleton for u in self.rows if u.username}
        return username.skeleton in skeletons | self.retired_skeletons

    async def update(self, user: User) -> None:
        """The real repository writes columns; here the entity is already the stored object,
        so this only has to prove the use case remembered to call it."""
        self.updates += 1
        if not any(u.id == user.id for u in self.rows):
            raise UserNotFoundError

    async def list_purgeable(self, cutoff: datetime, limit: int) -> list[User]:
        stale = [u for u in self.rows if u.deleted_at is not None and u.deleted_at < cutoff]
        return sorted(stale, key=lambda u: u.deleted_at or cutoff)[:limit]

    async def hard_delete(self, user_id: UserId) -> None:
        self.rows = [u for u in self.rows if u.id != user_id]

    async def retire_username(self, username: Username) -> None:
        self.retired.add(username.value)
        self.retired_skeletons.add(username.skeleton)

    async def add(self, user: User) -> User:
        if any(u.email == user.email for u in self.rows):
            raise EmailAlreadyTakenError
        if user.username and any(u.username == user.username for u in self.rows):
            raise UsernameAlreadyTakenError
        user.id = UserId(self._next_id)
        self._next_id += 1
        self.rows.append(user)
        return user


class FakeRefreshTokenRepository(RefreshTokenRepository):
    def __init__(self) -> None:
        self.rows: dict[TokenJti, RefreshToken] = {}

    async def add(self, token: RefreshToken) -> None:
        self.rows[token.jti] = token

    async def get(self, jti: TokenJti) -> RefreshToken | None:
        return self.rows.get(jti)

    async def revoke(self, jti: TokenJti, reason: RevocationReason) -> bool:
        token = self.rows.get(jti)
        if token is None or token.is_revoked:
            return False
        token.revoke(reason, datetime.now(UTC))
        return True

    async def list_active_for_user(self, user_id: UserId) -> list[RefreshToken]:
        live = [t for t in self.rows.values() if t.user_id == user_id and not t.is_revoked]
        return sorted(live, key=lambda t: t.issued_at, reverse=True)

    async def revoke_for_user(
        self, jti: TokenJti, user_id: UserId, reason: RevocationReason
    ) -> bool:
        token = self.rows.get(jti)
        if token is None or token.user_id != user_id or token.is_revoked:
            return False
        token.revoke(reason, datetime.now(UTC))
        return True

    async def touch(self, jti: TokenJti, used_at: datetime) -> None:
        token = self.rows.get(jti)
        if token is not None:
            token.last_used_at = used_at

    async def delete_expired_before(self, cutoff: datetime, limit: int) -> int:
        doomed = [jti for jti, t in self.rows.items() if t.expires_at < cutoff][:limit]
        for jti in doomed:
            del self.rows[jti]
        return len(doomed)

    async def revoke_all_for_user(self, user_id: UserId, reason: RevocationReason) -> int:
        active = [t for t in self.rows.values() if t.user_id == user_id and not t.is_revoked]
        for token in active:
            token.revoke(reason, datetime.now(UTC))
        return len(active)

    def active_count(self, user_id: UserId) -> int:
        return sum(1 for t in self.rows.values() if t.user_id == user_id and not t.is_revoked)


class FakePasswordHasher(PasswordHasher):
    """Reversible on purpose, so a wrong password is detectable without real bcrypt cost."""

    def __init__(self) -> None:
        self.dummy_calls = 0
        self.verify_calls = 0

    async def hash(self, password: RawPassword) -> PasswordHash:
        return PasswordHash(f"hashed:{password.value}")

    async def verify(self, password: RawPassword, password_hash: PasswordHash) -> bool:
        self.verify_calls += 1
        return password_hash.value == f"hashed:{password.value}"

    async def verify_dummy(self) -> None:
        self.dummy_calls += 1


class FakeUnitOfWork(UnitOfWork):
    def __init__(self) -> None:
        self.callbacks: list[AfterCommit] = []
        self.commits = 0
        self.rollbacks = 0

    async def commit(self) -> None:
        self.commits += 1
        callbacks, self.callbacks = self.callbacks, []
        for callback in callbacks:
            await callback()

    async def rollback(self) -> None:
        self.rollbacks += 1

    def after_commit(self, callback: AfterCommit) -> None:
        self.callbacks.append(callback)


class FakeCache(Cache):
    """Set `unavailable` to make every call raise, which is how the fail-closed and
    best-effort paths are exercised without a real Redis."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.expiries: dict[str, int] = {}
        self.unavailable = False

    def _guard(self) -> None:
        if self.unavailable:
            raise CacheUnavailableError("fake cache is unavailable")

    async def get(self, key: str) -> str | None:
        self._guard()
        return self.values.get(key)

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        self._guard()
        self.values[key] = value
        self.expiries[key] = ttl_seconds

    async def increment(self, key: str, ttl_seconds: int) -> int:
        self._guard()
        count = int(self.values.get(key, "0")) + 1
        self.values[key] = str(count)
        if count == 1:
            self.expiries[key] = ttl_seconds
        return count

    async def adjust(self, key: str, delta: int, ttl_seconds: int) -> int:
        self._guard()
        count = max(int(self.values.get(key, "0")) + delta, 0)
        self.values[key] = str(count)
        self.expiries[key] = ttl_seconds
        return count

    async def ttl(self, key: str) -> int | None:
        self._guard()
        return self.expiries.get(key)

    async def delete(self, *keys: str) -> None:
        self._guard()
        for key in keys:
            self.values.pop(key, None)
            self.expiries.pop(key, None)

    async def add(self, key: str, value: str, ttl_seconds: int) -> bool:
        self._guard()
        if key in self.values:
            return False
        self.values[key] = value
        self.expiries[key] = ttl_seconds
        return True

    async def delete_if(self, key: str, value: str) -> None:
        self._guard()
        if self.values.get(key) == value:
            await self.delete(key)


class FakeRateLimiter(RateLimiter):
    def __init__(self) -> None:
        self.hits: dict[str, int] = {}
        self.unavailable = False
        self.retry_after_seconds = 42

    async def consume(self, key: str, *, limit: int, window_seconds: int) -> RateLimitDecision:
        if self.unavailable:
            raise RateLimiterUnavailableError("fake limiter is unavailable")
        used = self.hits.get(key, 0)
        if used >= limit:
            return RateLimitDecision(allowed=False, retry_after_seconds=self.retry_after_seconds)
        self.hits[key] = used + 1
        return RateLimitDecision(allowed=True, retry_after_seconds=0)

    async def usage(self, key: str, *, window_seconds: int) -> int:
        if self.unavailable:
            raise RateLimiterUnavailableError("fake limiter is unavailable")
        return self.hits.get(key, 0)


class FakeTokenDenylist(TokenDenylist):
    def __init__(self) -> None:
        self.blocked: dict[str, int] = {}
        self.cutoffs: dict[str, datetime] = {}
        self.unavailable = False

    async def block(self, jti: str, ttl_seconds: int) -> None:
        if self.unavailable:
            raise TokenDenylistUnavailableError("fake denylist is unavailable")
        self.blocked[jti] = ttl_seconds

    async def is_blocked(self, jti: str) -> bool:
        if self.unavailable:
            raise TokenDenylistUnavailableError("fake denylist is unavailable")
        return jti in self.blocked

    async def block_issued_before(self, subject: str, cutoff: datetime, ttl_seconds: int) -> None:
        if self.unavailable:
            raise TokenDenylistUnavailableError("fake denylist is unavailable")
        self.cutoffs[subject] = cutoff

    async def cutoff_for(self, subject: str) -> datetime | None:
        if self.unavailable:
            raise TokenDenylistUnavailableError("fake denylist is unavailable")
        return self.cutoffs.get(subject)


class FakeAdvisoryLock(AdvisoryLock):
    def __init__(self, *, available: bool = True) -> None:
        self.available = available
        self.requested: list[str] = []

    async def try_acquire(self, name: str) -> bool:
        self.requested.append(name)
        return self.available


class FakeIdentityRepository(IdentityRepository):
    def __init__(self) -> None:
        self.rows: list[LinkedIdentity] = []

    async def owner(self, provider: Provider, subject: str) -> UserId | None:
        return next(
            (i.user_id for i in self.rows if i.provider == provider and i.subject == subject),
            None,
        )

    async def for_user(self, user_id: UserId) -> list[LinkedIdentity]:
        return [i for i in self.rows if i.user_id == user_id]

    async def add(self, identity: LinkedIdentity) -> None:
        self.rows.append(identity)

    async def remove(self, user_id: UserId, provider: Provider) -> bool:
        kept = [i for i in self.rows if not (i.user_id == user_id and i.provider == provider)]
        removed = len(kept) != len(self.rows)
        self.rows = kept
        return removed

    async def remove_all(self, user_id: UserId) -> int:
        kept = [i for i in self.rows if i.user_id != user_id]
        removed = len(self.rows) - len(kept)
        self.rows = kept
        return removed


class FakeApiTokenRepository(ApiTokenRepository):
    """Counts active tokens per account; the rows themselves are the repository's business."""

    def __init__(self) -> None:
        self.active: dict[int, int] = {}

    async def add(self, token: ApiToken) -> ApiToken:
        self.active[token.user_id.value] = self.active.get(token.user_id.value, 0) + 1
        return token

    async def list_for(self, user_id: UserId) -> list[ApiToken]:
        return []

    async def count_active(self, user_id: UserId) -> int:
        return self.active.get(user_id.value, 0)

    async def revoke(self, user_id: UserId, token_id: int, at: datetime) -> bool:
        return False

    async def revoke_all(self, user_id: UserId, at: datetime) -> int:
        return self.active.pop(user_id.value, 0)

    async def find_active(self, token_hash: str) -> ApiToken | None:
        return None
