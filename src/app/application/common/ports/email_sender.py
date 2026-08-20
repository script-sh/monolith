from abc import ABC, abstractmethod


class EmailDeliveryError(Exception):
    """Raised instead of a transport error, so callers decide whether a send failure is
    worth surfacing to the user."""


class EmailSender(ABC):
    @abstractmethod
    async def send(self, *, to: str, subject: str, body: str) -> None:
        """Plain text only. Delivery is best effort from the caller's perspective: never let
        a mail failure reveal whether an address is registered."""
