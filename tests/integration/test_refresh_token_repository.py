from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy.exc import IntegrityError

from src.app.domain.users.entities.refresh_token import RefreshToken
from src.app.domain.users.entities.user import User
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import PasswordHash
from src.app.domain.users.value_objects.revocation_reason import RevocationReason
from src.app.domain.users.value_objects.token_jti import TokenJti
from src.app.domain.users.value_objects.user_id import UserId
from src.app.infrastructure.persistence.sqlalchemy.repositories.refresh_token_repository import (
    SqlAlchemyRefreshTokenRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.user_repository import (
    SqlAlchemyUserRepository,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration

ISSUED_AT = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)
TTL_SECONDS = 3600


async def store_user(session: AsyncSession, email: str = "user@example.com") -> UserId:
    stored = await SqlAlchemyUserRepository(session).add(
        User.register(
            email=Email(email),
            password_hash=PasswordHash("$2b$04$hash"),
            registered_at=ISSUED_AT,
        )
    )
    assert stored.id is not None
    return stored.id


def build_token(user_id: UserId, issued_at: datetime = ISSUED_AT) -> RefreshToken:
    return RefreshToken.issue(user_id=user_id, ttl_seconds=TTL_SECONDS, issued_at=issued_at)


async def test_a_stored_token_round_trips(session: AsyncSession) -> None:
    repository = SqlAlchemyRefreshTokenRepository(session)
    token = build_token(await store_user(session))
    await repository.add(token)

    loaded = await repository.get(token.jti)

    assert loaded is not None
    assert loaded.jti == token.jti
    assert loaded.expires_at == token.expires_at
    assert loaded.revoked_at is None


async def test_an_unknown_jti_is_none(session: AsyncSession) -> None:
    assert await SqlAlchemyRefreshTokenRepository(session).get(TokenJti.generate()) is None


class TestRevoke:
    async def test_the_first_revocation_wins(self, session: AsyncSession) -> None:
        repository = SqlAlchemyRefreshTokenRepository(session)
        token = build_token(await store_user(session))
        await repository.add(token)

        assert await repository.revoke(token.jti, RevocationReason.ROTATED) is True

    async def test_a_second_revocation_reports_false(self, session: AsyncSession) -> None:
        """This False with the row still present is the replay signal the use case acts on."""
        repository = SqlAlchemyRefreshTokenRepository(session)
        token = build_token(await store_user(session))
        await repository.add(token)
        await repository.revoke(token.jti, RevocationReason.ROTATED)

        assert await repository.revoke(token.jti, RevocationReason.ROTATED) is False
        assert await repository.get(token.jti) is not None

    async def test_an_unknown_jti_also_reports_false(self, session: AsyncSession) -> None:
        """Indistinguishable from a replay by return value alone, so the use case must
        also consult get() to tell a forged token from a rotated one."""
        repository = SqlAlchemyRefreshTokenRepository(session)

        assert await repository.revoke(TokenJti.generate(), RevocationReason.ROTATED) is False

    async def test_revoking_does_not_move_the_expiry(self, session: AsyncSession) -> None:
        repository = SqlAlchemyRefreshTokenRepository(session)
        token = build_token(await store_user(session))
        await repository.add(token)

        await repository.revoke(token.jti, RevocationReason.ROTATED)
        loaded = await repository.get(token.jti)

        assert loaded is not None
        assert loaded.expires_at == token.expires_at
        assert loaded.revoked_at is not None

    async def test_an_already_expired_token_can_still_be_revoked(
        self, session: AsyncSession
    ) -> None:
        """Expiry is a domain judgement, not a query filter, so the row is still there."""
        repository = SqlAlchemyRefreshTokenRepository(session)
        expired = build_token(await store_user(session), issued_at=ISSUED_AT - timedelta(days=30))
        await repository.add(expired)

        assert expired.is_expired(ISSUED_AT) is True
        assert await repository.revoke(expired.jti, RevocationReason.ROTATED) is True

    async def test_it_leaves_other_tokens_alone(self, session: AsyncSession) -> None:
        repository = SqlAlchemyRefreshTokenRepository(session)
        user_id = await store_user(session)
        first, second = build_token(user_id), build_token(user_id)
        await repository.add(first)
        await repository.add(second)

        await repository.revoke(first.jti, RevocationReason.ROTATED)
        untouched = await repository.get(second.jti)

        assert untouched is not None
        assert untouched.revoked_at is None


class TestRevokeAllForUser:
    async def test_it_counts_only_what_it_revoked(self, session: AsyncSession) -> None:
        repository = SqlAlchemyRefreshTokenRepository(session)
        user_id = await store_user(session)
        for _ in range(3):
            await repository.add(build_token(user_id))

        assert await repository.revoke_all_for_user(user_id, RevocationReason.LOGOUT) == 3

    async def test_already_revoked_tokens_are_not_counted_again(
        self, session: AsyncSession
    ) -> None:
        repository = SqlAlchemyRefreshTokenRepository(session)
        user_id = await store_user(session)
        first, second = build_token(user_id), build_token(user_id)
        await repository.add(first)
        await repository.add(second)
        await repository.revoke(first.jti, RevocationReason.ROTATED)

        assert await repository.revoke_all_for_user(user_id, RevocationReason.LOGOUT) == 1

    async def test_a_second_sweep_revokes_nothing(self, session: AsyncSession) -> None:
        repository = SqlAlchemyRefreshTokenRepository(session)
        user_id = await store_user(session)
        await repository.add(build_token(user_id))
        await repository.revoke_all_for_user(user_id, RevocationReason.LOGOUT)

        assert await repository.revoke_all_for_user(user_id, RevocationReason.LOGOUT) == 0

    async def test_a_user_with_no_tokens_revokes_nothing(self, session: AsyncSession) -> None:
        repository = SqlAlchemyRefreshTokenRepository(session)

        user_id = await store_user(session)

        assert await repository.revoke_all_for_user(user_id, RevocationReason.LOGOUT) == 0

    async def test_another_users_sessions_are_untouched(self, session: AsyncSession) -> None:
        """A replay must not log out unrelated accounts."""
        repository = SqlAlchemyRefreshTokenRepository(session)
        victim = await store_user(session, "victim@example.com")
        bystander = await store_user(session, "bystander@example.com")
        await repository.add(build_token(victim))
        bystander_token = build_token(bystander)
        await repository.add(bystander_token)

        await repository.revoke_all_for_user(victim, RevocationReason.LOGOUT)
        loaded = await repository.get(bystander_token.jti)

        assert loaded is not None
        assert loaded.revoked_at is None

    async def test_an_unknown_user_revokes_nothing(self, session: AsyncSession) -> None:
        repository = SqlAlchemyRefreshTokenRepository(session)

        assert await repository.revoke_all_for_user(UserId(999_999), RevocationReason.LOGOUT) == 0


async def test_a_token_for_a_nonexistent_user_is_rejected(session: AsyncSession) -> None:
    """The foreign key is the last line of defence against orphaned sessions."""
    repository = SqlAlchemyRefreshTokenRepository(session)

    with pytest.raises(IntegrityError):
        await repository.add(build_token(UserId(999_999)))


async def test_two_tokens_cannot_share_a_jti(session: AsyncSession) -> None:
    repository = SqlAlchemyRefreshTokenRepository(session)
    user_id = await store_user(session)
    jti = TokenJti.generate()
    await repository.add(
        RefreshToken(
            jti=jti,
            user_id=user_id,
            issued_at=ISSUED_AT,
            expires_at=ISSUED_AT + timedelta(seconds=TTL_SECONDS),
        )
    )

    with pytest.raises(IntegrityError):
        await repository.add(
            RefreshToken(
                jti=jti,
                user_id=user_id,
                issued_at=ISSUED_AT,
                expires_at=ISSUED_AT + timedelta(seconds=TTL_SECONDS),
            )
        )
