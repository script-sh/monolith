from src.app.core.errors.base import (
    ConflictError,
    ServiceUnavailableError,
    UnauthorizedError,
    ValidationError,
)


class MfaUnavailableError(ServiceUnavailableError):
    """`MFA_SPEC.md` M2: no key, so no secret can be sealed or read; fails closed."""

    code = "mfa_unavailable"

    def __init__(self) -> None:
        super().__init__("Two-factor sign-in is not available on this server right now.")


class MfaAlreadyEnabledError(ConflictError):
    code = "mfa_enabled"

    def __init__(self) -> None:
        super().__init__("Two-factor sign-in is already on. Turn it off first to set it up again.")


class MfaNotEnabledError(ConflictError):
    code = "mfa_not_enabled"

    def __init__(self) -> None:
        super().__init__("Two-factor sign-in is not on for this account.")


class MfaNotSetUpError(ConflictError):
    code = "mfa_not_set_up"

    def __init__(self) -> None:
        super().__init__("Start the setup first; there is no secret to confirm.")


class InvalidMfaCodeError(ValidationError):
    """A wrong code where the caller is already signed in: a 422 on the field, not a 401 that a
    client would read as an expired session."""

    code = "invalid_mfa_code"
    field = "code"

    def __init__(self) -> None:
        super().__init__("That code is not right. Use the current one from your app.")


class WrongMfaCodeError(UnauthorizedError):
    """A wrong code on the second step of a sign-in; the challenge stays usable (M4)."""

    code = "invalid_mfa_code"
    field = "code"

    def __init__(self) -> None:
        super().__init__("That code is not right. Use the current one from your app.")


class MfaChallengeExpiredError(UnauthorizedError):
    """Unknown, expired, spent or worn out: the sign-in starts again (M4)."""

    code = "mfa_challenge_expired"

    def __init__(self) -> None:
        super().__init__("This sign-in has expired. Sign in again.")
