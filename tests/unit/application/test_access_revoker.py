from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.users.services.access_revoker import AccessRevoker
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.infrastructure.security.jwt_provider import JwtTokenService
    from tests.unit.application.fakes import FakeTokenDenylist

USER_ID = UserId(1)


async def test_it_blocks_the_presented_token(
    access_revoker: AccessRevoker, tokens: JwtTokenService, denylist: FakeTokenDenylist
) -> None:
    issued = tokens.issue_access(USER_ID)

    await access_revoker.revoke(issued.token)

    assert len(denylist.blocked) == 1


async def test_the_entry_expires_with_the_token_rather_than_outliving_it(
    tokens: JwtTokenService, denylist: FakeTokenDenylist
) -> None:
    """A longer TTL would pile up dead entries; a shorter one would un-revoke the token."""
    issued = tokens.issue_access(USER_ID)

    await AccessRevoker(tokens, denylist, 900).revoke(issued.token)

    ttl = next(iter(denylist.blocked.values()))
    assert 0 < ttl <= issued.expires_in


async def test_nothing_is_blocked_without_a_token(
    access_revoker: AccessRevoker, denylist: FakeTokenDenylist
) -> None:
    await access_revoker.revoke(None)
    await access_revoker.revoke("")

    assert denylist.blocked == {}


async def test_an_unreadable_token_is_ignored_rather_than_raising(
    access_revoker: AccessRevoker, denylist: FakeTokenDenylist
) -> None:
    """It is already unusable, so there is nothing to deny - and logout must not fail."""
    await access_revoker.revoke("not-a-token")

    assert denylist.blocked == {}


async def test_a_refresh_token_presented_here_is_ignored(
    access_revoker: AccessRevoker, tokens: JwtTokenService, denylist: FakeTokenDenylist
) -> None:
    await access_revoker.revoke(tokens.issue_refresh(USER_ID).token)

    assert denylist.blocked == {}


async def test_revocation_is_best_effort_when_the_denylist_is_down(
    access_revoker: AccessRevoker, tokens: JwtTokenService, denylist: FakeTokenDenylist
) -> None:
    """Otherwise a Redis outage would leave a user unable to log out at all."""
    denylist.unavailable = True

    await access_revoker.revoke(tokens.issue_access(USER_ID).token)


async def test_revoking_everything_records_a_cutoff(
    access_revoker: AccessRevoker, denylist: FakeTokenDenylist
) -> None:
    """A reset arrives unauthenticated, so age is the only handle on a live token."""
    await access_revoker.revoke_all_for(USER_ID)

    assert str(USER_ID.value) in denylist.cutoffs


async def test_a_cutoff_is_best_effort_when_the_denylist_is_down(
    access_revoker: AccessRevoker, denylist: FakeTokenDenylist
) -> None:
    denylist.unavailable = True

    await access_revoker.revoke_all_for(USER_ID)


async def test_a_token_issued_before_the_cutoff_is_refused_and_one_after_it_is_not(
    tokens: JwtTokenService, denylist: FakeTokenDenylist
) -> None:
    """W3: `revoke_all_for` writes the cutoff; before this was read, a reset left every live
    access token working for its whole lifetime."""
    from datetime import UTC, datetime, timedelta

    from src.app.application.common.ports.token_service import AccessTokenClaims

    cutoff = datetime(2026, 11, 21, 12, 0, 5, 700_000, tzinfo=UTC)
    await denylist.block_issued_before(str(USER_ID.value), cutoff, 900)

    def claims(issued_at: datetime) -> AccessTokenClaims:
        return AccessTokenClaims(
            user_id=USER_ID,
            jti=tokens.decode_access(tokens.issue_access(USER_ID).token).jti,
            issued_at=issued_at,
            expires_at=issued_at + timedelta(minutes=15),
        )

    assert await denylist.refuses(claims(datetime(2026, 11, 21, 12, 0, 4, tzinfo=UTC)))
    assert not await denylist.refuses(claims(datetime(2026, 11, 21, 12, 0, 5, tzinfo=UTC)))
    assert not await denylist.refuses(claims(datetime(2026, 11, 21, 12, 0, 6, tzinfo=UTC)))
