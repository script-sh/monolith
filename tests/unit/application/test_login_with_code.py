"""The policy around an emailed code: who is told what, and what counts against whom.

The atomicity and the attempt budget live in the Redis adapter and are covered against a real
Redis; this is everything above it.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from src.app.application.common.ports.login_code import LoginCodes, LoginCodeUnavailableError
from src.app.application.users.dto.session_dto import SessionDTO
from src.app.application.users.services.login_code_mailer import LoginCodeMailer
from src.app.application.users.use_cases.login_with_code import LoginWithCode, RequestLoginCode
from src.app.core.config.settings import LoginCodeSettings
from src.app.core.errors.base import ServiceUnavailableError
from src.app.domain.users.entities.user import User
from src.app.domain.users.errors.user_errors import InvalidCredentialsError
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import PasswordHash

if TYPE_CHECKING:
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.first_verification import FirstVerification
    from src.app.application.users.services.second_factor import SecondFactor
    from tests.unit.application.conftest import RecordingEmailSender
    from tests.unit.application.fakes import FakeCache, FakeUnitOfWork, FakeUserRepository

EMAIL = "user@example.com"
REGISTERED_AT = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)
FAILURES = "authn:login:fail:{}"


class FakeLoginCodes(LoginCodes):
    """Counts `redeem` calls, because two of the properties here are about *whether* the store
    was asked, not only about what it answered."""

    def __init__(self) -> None:
        self.pending: dict[str, str] = {}
        self.issues = 0
        self.redeems = 0
        self.unavailable = False

    async def issue(self, subject: str, ttl_seconds: int) -> str:
        self.issues += 1
        self.pending[subject] = f"{self.issues:06d}"
        return self.pending[subject]

    async def redeem(
        self,
        subject: str,
        code: str,
        max_attempts: int,
        *,
        max_failures: int,
        failure_window_seconds: int,
    ) -> bool:
        if self.unavailable:
            raise LoginCodeUnavailableError("fake store is unavailable")
        self.redeems += 1
        if self.pending.get(subject) == code:
            del self.pending[subject]
            return True
        return False


@pytest.fixture
def codes() -> FakeLoginCodes:
    return FakeLoginCodes()


@pytest.fixture
def settings() -> LoginCodeSettings:
    return LoginCodeSettings(_env_file=None)


@pytest.fixture
def code_mailer(
    codes: FakeLoginCodes,
    sender: RecordingEmailSender,
    cache: FakeCache,
    settings: LoginCodeSettings,
) -> LoginCodeMailer:
    return LoginCodeMailer(codes, sender, cache, settings)  # type: ignore[arg-type]


@pytest.fixture
def request_code(
    users: FakeUserRepository, code_mailer: LoginCodeMailer, throttle: AuthThrottle
) -> RequestLoginCode:
    return RequestLoginCode(users, code_mailer, throttle)


@pytest.fixture
def sign_in(
    users: FakeUserRepository,
    codes: FakeLoginCodes,
    second_factor: SecondFactor,
    throttle: AuthThrottle,
    settings: LoginCodeSettings,
    first_verification: FirstVerification,
    unit_of_work: FakeUnitOfWork,
) -> LoginWithCode:
    return LoginWithCode(
        users, codes, second_factor, throttle, settings, first_verification, unit_of_work
    )


async def store_user(users: FakeUserRepository, *, deleted: bool = False) -> User:
    user = User.register(
        email=Email(EMAIL), password_hash=PasswordHash("unused"), registered_at=REGISTERED_AT
    )
    if deleted:
        user.soft_delete(REGISTERED_AT)
    return await users.add(user)


def mailed_code(sender: RecordingEmailSender) -> str:
    match = re.search(r"\b(\d{6})\b", sender.sent[-1][1])
    assert match is not None, sender.sent[-1][1]
    return match.group(1)


def failure_count(cache: FakeCache, email: str) -> int:
    return int(cache.values.get(FAILURES.format(hashlib.sha256(email.encode()).hexdigest()), "0"))


class TestRequestingACode:
    @pytest.mark.parametrize(
        "address", ["nobody@example.com", "not an address", "deactivated@example.com"]
    )
    async def test_an_unusable_address_gets_no_mail_and_no_error(
        self,
        request_code: RequestLoginCode,
        users: FakeUserRepository,
        sender: RecordingEmailSender,
        address: str,
    ) -> None:
        """Unknown, malformed and deactivated all look the same from outside, which is the only
        reason the endpoint can answer 202 for everyone."""
        await store_user(users)
        deactivated = User.register(
            email=Email("deactivated@example.com"),
            password_hash=PasswordHash("unused"),
            registered_at=REGISTERED_AT,
        )
        deactivated.soft_delete(REGISTERED_AT)
        await users.add(deactivated)

        await request_code.execute(address)

        assert sender.sent == []

    async def test_a_registered_address_is_mailed_a_six_digit_code(
        self,
        request_code: RequestLoginCode,
        users: FakeUserRepository,
        sender: RecordingEmailSender,
    ) -> None:
        await store_user(users)

        await request_code.execute(EMAIL)

        assert [to for to, _ in sender.sent] == [EMAIL]
        assert re.fullmatch(r"\d{6}", mailed_code(sender))

    async def test_a_second_request_inside_the_cooldown_neither_mails_nor_replaces_the_code(
        self,
        request_code: RequestLoginCode,
        sign_in: LoginWithCode,
        users: FakeUserRepository,
        sender: RecordingEmailSender,
        codes: FakeLoginCodes,
    ) -> None:
        """Issuing anyway would let anyone who knows an address keep replacing the owner's
        pending code, so the first mail would stop working the moment a stranger asked."""
        await store_user(users)
        await request_code.execute(EMAIL)
        first = mailed_code(sender)

        await request_code.execute(EMAIL)

        assert len(sender.sent) == 1
        assert codes.issues == 1
        assert isinstance(await sign_in.execute(EMAIL, first), SessionDTO)


class TestSigningIn:
    async def test_an_unknown_address_and_a_wrong_code_are_indistinguishable_and_both_count(
        self,
        sign_in: LoginWithCode,
        request_code: RequestLoginCode,
        users: FakeUserRepository,
        sender: RecordingEmailSender,
        cache: FakeCache,
    ) -> None:
        """Failures are recorded for an address that does not exist as well, or the eventual 429
        would reveal which addresses do."""
        await store_user(users)
        await request_code.execute(EMAIL)
        wrong = "999999" if mailed_code(sender) != "999999" else "888888"

        with pytest.raises(InvalidCredentialsError) as bad_code:
            await sign_in.execute(EMAIL, wrong)
        with pytest.raises(InvalidCredentialsError) as no_account:
            await sign_in.execute("nobody@example.com", wrong)

        assert type(bad_code.value) is type(no_account.value)
        assert str(bad_code.value) == str(no_account.value)
        assert failure_count(cache, EMAIL) == 1
        assert failure_count(cache, "nobody@example.com") == 1

    async def test_an_unknown_address_still_asks_the_store_once(
        self, sign_in: LoginWithCode, codes: FakeLoginCodes
    ) -> None:
        """A known account costs a round trip, so an unknown one must too, or the difference in
        latency says which is which. The password flow spends a dummy hash for the same reason."""
        with pytest.raises(InvalidCredentialsError):
            await sign_in.execute("nobody@example.com", "123456")

        assert codes.redeems == 1

    @pytest.mark.parametrize("malformed", ["12345", "1234567", "١٢٣٤٥٦", " 12345"])
    async def test_a_code_that_cannot_be_right_is_not_spent_as_a_guess(
        self,
        sign_in: LoginWithCode,
        request_code: RequestLoginCode,
        users: FakeUserRepository,
        codes: FakeLoginCodes,
        malformed: str,
    ) -> None:
        """Sent to the store it would burn one of the owner's five attempts on something that
        never had a chance. Arabic-Indic digits are the case `str.isdigit` alone gets wrong."""
        await store_user(users)
        await request_code.execute(EMAIL)

        with pytest.raises(InvalidCredentialsError):
            await sign_in.execute(EMAIL, malformed)

        assert codes.redeems == 0

    async def test_the_right_code_signs_in_once_and_stamps_the_address_verified(
        self,
        sign_in: LoginWithCode,
        request_code: RequestLoginCode,
        users: FakeUserRepository,
        sender: RecordingEmailSender,
    ) -> None:
        """Entering the code proves the mailbox, and Phase 4 OAuth auto-linking reads this
        column to decide whether linking on an email is safe."""
        user = await store_user(users)
        assert user.email_verified_at is None
        await request_code.execute(EMAIL)
        code = mailed_code(sender)

        session = await sign_in.execute(EMAIL, code)

        assert isinstance(session, SessionDTO)
        assert session.access_token
        assert (await users.get_by_email(Email(EMAIL))).email_verified_at is not None  # type: ignore[union-attr]
        with pytest.raises(InvalidCredentialsError):
            await sign_in.execute(EMAIL, code)

    async def test_an_unavailable_store_is_a_503_and_never_a_401_or_a_sign_in(
        self,
        sign_in: LoginWithCode,
        request_code: RequestLoginCode,
        users: FakeUserRepository,
        sender: RecordingEmailSender,
        codes: FakeLoginCodes,
    ) -> None:
        """Reading an outage as "wrong code" would tell a real user their correct code was
        refused, and would hide the outage from anyone watching for 5xx."""
        await store_user(users)
        await request_code.execute(EMAIL)
        code = mailed_code(sender)
        codes.unavailable = True

        with pytest.raises(ServiceUnavailableError):
            await sign_in.execute(EMAIL, code)
