from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.domain.users.value_objects.email import Email

if TYPE_CHECKING:
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.domain.users.repositories.user_repository import UserRepository


class CheckEmail:
    """Tells the sign-in funnel whether to ask for a password or offer to create one.

    Deliberately an enumeration oracle, and no worse than registration already is: that
    answers 409 for a taken address. Rate limiting is what keeps it from being a cheap
    way to harvest addresses, so the throttle here fails closed.
    """

    def __init__(self, users: UserRepository, throttle: AuthThrottle) -> None:
        self._users = users
        self._throttle = throttle

    async def execute(self, email: str, *, client_ip: str | None = None) -> bool:
        await self._throttle.check_email_probe(client_ip=client_ip)
        # Deactivated accounts count as taken: registering over one is refused, and the
        # password step is what triggers the reactivation mail.
        return await self._users.email_exists(Email(email))
