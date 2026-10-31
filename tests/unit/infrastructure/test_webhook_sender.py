"""The delivery-time guard (`NOTIFICATIONS_SPEC.md` N7): a name is judged by what it resolves to
when the request is made, not by what it looked like when the channel was saved."""

from __future__ import annotations

from src.app.infrastructure.external.webhook_sender import HttpxWebhookSender


async def test_a_name_that_resolves_to_this_machine_is_refused_before_connecting() -> None:
    result = await HttpxWebhookSender().post("https://localhost:9/in", b"{}", {})

    assert (result.status, result.error) == (None, "blocked_address")


async def test_plain_http_is_refused_outside_development() -> None:
    result = await HttpxWebhookSender().post("http://hooks.example.com/in", b"{}", {})

    assert result.error == "not_https"
