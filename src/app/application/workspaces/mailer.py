from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.email_sender import EmailDeliveryError
from src.app.core.logging.logger import get_logger

if TYPE_CHECKING:
    from src.app.application.common.ports.email_sender import EmailSender
    from src.app.core.config.settings import EmailSettings

logger = get_logger(__name__)

_SUBJECT: Final = "You are invited to {workspace} on script.sh"
_BODY: Final = """{inviter} invited you to the organisation "{workspace}" as {role}.

Accept with the account registered to this address:

{link}

The link expires in 7 days. If you did not expect this, ignore this email.
"""


class InvitationMailer:
    """A send failure is logged, never raised: the invitation exists either way and an admin
    can revoke it and invite again."""

    def __init__(self, sender: EmailSender, settings: EmailSettings) -> None:
        self._sender = sender
        self._settings = settings

    async def send(
        self, *, to: str, token: str, workspace: str, role: str, inviter: str | None
    ) -> None:
        link = f"{self._settings.public_base_url}/invite?token={token}"
        try:
            await self._sender.send(
                to=to,
                subject=_SUBJECT.format(workspace=workspace),
                body=_BODY.format(
                    inviter=inviter or "Somebody", workspace=workspace, role=role, link=link
                ),
            )
        except EmailDeliveryError:
            logger.warning("Could not deliver an invitation", exc_info=True)
