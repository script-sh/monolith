from __future__ import annotations

import asyncio
import smtplib
from email.message import EmailMessage
from typing import TYPE_CHECKING

from src.app.application.common.ports.email_sender import EmailDeliveryError, EmailSender

if TYPE_CHECKING:
    from src.app.core.config.settings import EmailSettings


class SmtpEmailSender(EmailSender):
    """smtplib runs in a worker thread: it is blocking, and a slow or unreachable SMTP
    server would otherwise stall the event loop for every concurrent request.

    The Gmail stopgap of DESIGN §7 lives behind this adapter; swapping in a transactional
    provider is a config change plus one class.
    """

    def __init__(self, settings: EmailSettings) -> None:
        self._settings = settings

    async def send(self, *, to: str, subject: str, body: str) -> None:
        message = EmailMessage()
        message["From"] = self._settings.sender
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body)
        try:
            await asyncio.to_thread(self._deliver, message)
        except (OSError, smtplib.SMTPException) as exc:
            raise EmailDeliveryError(str(exc)) from exc

    def _deliver(self, message: EmailMessage) -> None:
        with smtplib.SMTP(
            self._settings.smtp_host,
            self._settings.smtp_port,
            timeout=self._settings.smtp_timeout_seconds,
        ) as server:
            if self._settings.smtp_starttls:
                server.starttls()
            if self._settings.smtp_user and self._settings.smtp_password:
                server.login(
                    self._settings.smtp_user, self._settings.smtp_password.get_secret_value()
                )
            server.send_message(message)
