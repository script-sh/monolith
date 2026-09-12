import re
from dataclasses import dataclass
from typing import Final

from src.app.domain.shared.value_object import ValueObject
from src.app.domain.users.errors.user_errors import InvalidUsernameError

MIN_USERNAME_LENGTH = 3
MAX_USERNAME_LENGTH = 50

# Starts and ends alphanumeric, and never two separators in a row, so `a--b`, `-ab` and
# `ab_` are out: they read as typos and make near-identical handles easy to mint.
_ALLOWED_PATTERN: Final = re.compile(r"^[a-z0-9](?:[a-z0-9]|[_-](?![_-]))*[a-z0-9]$")
_ALL_DIGITS: Final = re.compile(r"^\d+$")

# Deliberately ASCII-only above, which already excludes every non-ASCII homoglyph. This
# folds the handful of same-script look-alikes that remain; multi-character folds like
# rn->m are left out, since they reject too many legitimate names.
_CONFUSABLES: Final = str.maketrans({"0": "o", "1": "l", "i": "l", "5": "s", "2": "z"})

# Protects both `/u/<name>` and every current or plausible root and API route. A handle
# colliding with one would be unreachable, and the collision is only discoverable later.
# `ghost` is the account a departing user's playbooks are reassigned to, and `shell` is the
# product's own name; both were claimable by anyone until this list grew.
RESERVED_USERNAMES: Final = frozenset(
    {
        "about",
        "account",
        "admin",
        "administrator",
        "api",
        "assets",
        "auth",
        "billing",
        "blog",
        "callback",
        "cdn",
        "create",
        "css",
        "delete",
        "docs",
        "edit",
        "explore",
        "ghost",
        "favicon",
        "feed",
        "forbidden",
        "health",
        "healthz",
        "help",
        "images",
        "img",
        "invite",
        "js",
        "legal",
        "login",
        "logout",
        "me",
        "messages",
        "mod",
        "moderator",
        "new",
        "news",
        "notifications",
        "null",
        "oauth",
        "official",
        "openapi",
        "playbook",
        "playbooks",
        "pricing",
        "privacy",
        "public",
        "pull",
        "redoc",
        "register",
        "robots",
        "root",
        "script-sh",
        "scriptsh",
        "search",
        "security",
        "self",
        "settings",
        "shell",
        "signin",
        "signup",
        "sitemap",
        "staff",
        "static",
        "status",
        "step",
        "steps",
        "support",
        "system",
        "terms",
        "true",
        "false",
        "undefined",
        "user",
        "users",
        "version",
        "versions",
        "u",
        "webhook",
        "webhooks",
        "well-known",
    }
)


@dataclass(frozen=True, slots=True)
class Username(ValueObject):
    """A public identity: it appears in `/u/<username>` and is never renamed once claimed."""

    value: str

    def __post_init__(self) -> None:
        normalized = self.value.strip().casefold()
        if not (MIN_USERNAME_LENGTH <= len(normalized) <= MAX_USERNAME_LENGTH):
            raise InvalidUsernameError(
                f"A username must be {MIN_USERNAME_LENGTH}-{MAX_USERNAME_LENGTH} characters long."
            )
        if not _ALLOWED_PATTERN.match(normalized):
            raise InvalidUsernameError(
                "A username may use lowercase letters, digits, underscores and hyphens, must "
                "start and end with a letter or digit, and may not repeat a separator."
            )
        if _ALL_DIGITS.match(normalized):
            raise InvalidUsernameError(
                "A username may not be only digits, which would be mistaken for an id."
            )
        object.__setattr__(self, "value", normalized)

    @property
    def is_reserved(self) -> bool:
        """Deliberately not enforced here. A reserved handle is well-formed, so refusing to
        construct one would make an existing holder's row unreadable the day its name is added
        to the list - and the list grows with every new top-level route. `UsernamePolicy` is
        where availability is judged."""
        return self.value in RESERVED_USERNAMES

    @property
    def skeleton(self) -> str:
        """What this handle looks like to a reader who is not checking closely, so `paypa1`
        and `paypal` cannot both exist and be mistaken for each other."""
        return self.value.translate(_CONFUSABLES)

    def __str__(self) -> str:
        return self.value
