from src.app.core.errors.base import (
    AppError,
    ConflictError,
    NotFoundError,
    UnauthorizedError,
    ValidationError,
)


class InvalidEmailError(ValidationError):
    code = "invalid_email"
    field = "email"


class InvalidUsernameError(ValidationError):
    code = "invalid_username"
    field = "username"


class WeakPasswordError(ValidationError):
    code = "weak_password"
    field = "password"


class InvalidUserIdError(ValidationError):
    code = "invalid_user_id"


class UserNotFoundError(NotFoundError):
    code = "user_not_found"

    def __init__(self) -> None:
        super().__init__("User not found.")


class EmailAlreadyTakenError(ConflictError):
    code = "email_already_taken"
    field = "email"

    def __init__(self) -> None:
        super().__init__("This email is already registered.")


class UsernameAlreadyTakenError(ConflictError):
    code = "username_already_taken"
    field = "username"

    def __init__(self) -> None:
        super().__init__("This username is already taken.")


class InvalidCredentialsError(UnauthorizedError):
    """One fixed message for every failure mode, so it cannot reveal whether an account exists."""

    code = "invalid_credentials"

    def __init__(self) -> None:
        super().__init__("Invalid email or password.")


class InvalidRefreshTokenError(UnauthorizedError):
    code = "invalid_refresh_token"

    def __init__(self) -> None:
        super().__init__("Invalid or expired refresh token.")


class RefreshTokenReuseError(InvalidRefreshTokenError):
    """Separate type for the security log; inherits code and message so a replay is unobservable."""


class InvalidVerificationTokenError(UnauthorizedError):
    code = "invalid_verification_token"

    def __init__(self) -> None:
        super().__init__("This verification link is invalid or has expired.")


class InvalidResetTokenError(UnauthorizedError):
    code = "invalid_reset_token"

    def __init__(self) -> None:
        super().__init__("This reset link is invalid or has expired.")


class UsernameAlreadyClaimedError(ConflictError):
    """A claimed handle is permanent: it is a public identity others may already link to."""

    code = "username_already_claimed"
    field = "username"

    def __init__(self) -> None:
        super().__init__("This account already has a username, which cannot be changed.")


class UsernameRetiredError(ConflictError):
    code = "username_retired"
    field = "username"

    def __init__(self) -> None:
        super().__init__("This username is no longer available.")


class UsernameReservedError(ConflictError):
    """Availability, not shape: the handle is well-formed, the platform just keeps it.

    A shape rule would be checked on the way out of the database as well as on the way in,
    so reserving a handle somebody already holds would make their row unreadable.
    """

    code = "username_reserved"
    field = "username"

    def __init__(self) -> None:
        super().__init__("This username is reserved.")


class InvalidReactivationTokenError(UnauthorizedError):
    code = "invalid_reactivation_token"

    def __init__(self) -> None:
        super().__init__("This reactivation link is invalid or has expired.")


class SessionNotFoundError(NotFoundError):
    """Also the answer for somebody else's session, which must not be distinguishable."""

    code = "session_not_found"

    def __init__(self) -> None:
        super().__init__("No such session.")


class GhostAccountMissingError(AppError):
    """The account a departing user's playbooks are reassigned to is not in the table.

    Raised before the purge sweep touches anything. Continuing without it would delete the
    accounts whose content the reassignment exists to preserve, which is the one outcome this
    job must never produce - so it stops, loudly, and leaves the data alone.
    """

    def __init__(self, username: str) -> None:
        super().__init__(
            f"The system account {username!r} is missing; refusing to purge anything. "
            "It is seeded by a migration - check that migrations have run."
        )
