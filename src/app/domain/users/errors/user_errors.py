from src.app.core.errors.base import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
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


class InvalidOnboardingIntentError(ValidationError):
    code = "invalid_onboarding_intent"
    field = "intent"

    def __init__(self) -> None:
        super().__init__("The intent is one of solo, team or company.")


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


class ReauthenticationRequiredError(ForbiddenError):
    """The caller is signed in but sent no proof for something a stolen access token must not be
    able to do (`AUTH_HARDENING.md` D22). Distinct from a wrong proof, which is
    `invalid_credentials`, so a client can ask instead of reporting an error."""

    code = "reauthentication_required"

    def __init__(self) -> None:
        super().__init__(
            "Confirm it is you: send your password, or for an account without one a current "
            "authenticator code or a sign-in code from your email."
        )


class EmailNotVerifiedError(ForbiddenError):
    code = "email_unverified"

    def __init__(self) -> None:
        super().__init__("Verify your email address first.")


class InvalidRefreshTokenError(UnauthorizedError):
    code = "invalid_refresh_token"

    def __init__(self) -> None:
        super().__init__("Invalid or expired refresh token.")


class RefreshTokenReuseError(InvalidRefreshTokenError):
    """Separate type for the security log; inherits code and message so a replay is unobservable."""


class InvalidHandoffCodeError(UnauthorizedError):
    """One answer for a missing binding, an unknown, spent or expired code, a code bound to
    another browser, a deactivated user and a dead source session (`AUTH_HARDENING.md` D27)."""

    code = "invalid_handoff_code"

    def __init__(self) -> None:
        super().__init__("This handoff code is invalid or has expired.")


class HandoffAccountMismatchError(ConflictError):
    code = "handoff_account_mismatch"

    def __init__(self) -> None:
        super().__init__("This browser is signed in as another account.")


class ConsoleUnavailableError(ServiceUnavailableError):
    code = "console_unavailable"

    def __init__(self) -> None:
        super().__init__("Console is not set up on this deployment.")


class HandoffUnavailableError(ServiceUnavailableError):
    code = "handoff_unavailable"

    def __init__(self) -> None:
        super().__init__("The handoff is temporarily unavailable.")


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


class OAuthStateInvalidError(UnauthorizedError):
    """Unknown, expired, spent, or not started in this browser (O4): one answer for all."""

    code = "oauth_state_invalid"

    def __init__(self) -> None:
        super().__init__("This sign-in has expired or was started elsewhere. Please start again.")


class OAuthCodeInvalidError(UnauthorizedError):
    code = "oauth_code_invalid"

    def __init__(self) -> None:
        super().__init__("The provider did not accept this sign-in. Please start again.")


class OAuthEmailUnverifiedError(ValidationError):
    code = "oauth_email_unverified"

    def __init__(self) -> None:
        super().__init__(
            "The provider has no verified email address for this account. Verify one there "
            "and try again."
        )


class OAuthAccountExistsError(ConflictError):
    """O7: the address belongs to an account that never proved it, so nothing is linked."""

    code = "oauth_account_exists"

    def __init__(self) -> None:
        super().__init__(
            "An account with this email already exists. Sign in to it, then connect the "
            "provider in settings."
        )


class OAuthAccountDeactivatedError(ForbiddenError):
    code = "oauth_account_deactivated"

    def __init__(self) -> None:
        super().__init__("This account is deactivated. We emailed a link that reactivates it.")


class IdentityTakenError(ConflictError):
    code = "oauth_identity_taken"

    def __init__(self) -> None:
        super().__init__("This provider account is already connected to another account.")


class ProviderAlreadyLinkedError(ConflictError):
    code = "oauth_provider_linked"

    def __init__(self) -> None:
        super().__init__("Another account at this provider is already connected.")


class OAuthUnavailableError(ServiceUnavailableError):
    code = "oauth_unavailable"

    def __init__(self) -> None:
        super().__init__("The provider cannot be reached right now. Please try again.")


class IdentityNotFoundError(NotFoundError):
    code = "identity_not_found"

    def __init__(self) -> None:
        super().__init__("No such connected account.")


class OAuthProviderNotFoundError(NotFoundError):
    code = "oauth_provider_not_found"

    def __init__(self) -> None:
        super().__init__("Sign-in with this provider is not available.")
