from __future__ import annotations

from src.app.application.common.ports.email_sender import EmailSender
from src.app.core.logging.logger import get_logger

logger = get_logger(__name__)


class ConsoleEmailSender(EmailSender):
    """Development backend: prints instead of sending, so a local run needs no SMTP server
    and a link can still be followed by hand."""

    async def send(self, *, to: str, subject: str, body: str) -> None:
        logger.info("Email to %s | %s\n%s", to, subject, body)
