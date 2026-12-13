from __future__ import annotations

from typing import TYPE_CHECKING, Any

from tests.e2e.test_access_tokens import sql
from tests.e2e.test_workspaces import WORKSPACES

if TYPE_CHECKING:
    import httpx


def chat_models(workspace: str) -> str:
    return f"{WORKSPACES}/{workspace}/ai/chat-models"


async def listed(
    migrated_url: str,
    provider: str,
    model: str = "vendor/m1",
    *,
    tool_calling: str = "true",
    prices: tuple[str, str] | None = None,
    complete: bool = False,
    effort: str = "NULL",
    forced_tools: str = "NULL",
) -> None:
    input_price, output_price = ("NULL", "NULL") if prices is None else prices
    style = "NULL" if effort == "NULL" else "'reasoning'"
    await sql(
        migrated_url,
        "INSERT INTO ai_model_catalog (provider_id, model, tool_calling, input_usd_per_mtok, "
        "output_usd_per_mtok, price_source, effort, effort_style, forced_tools, first_seen_at, "
        "last_seen_at) VALUES "
        f"('{provider}', '{model}', {tool_calling}, {input_price}, {output_price}, "
        f"{'NULL' if prices is None else repr('provider')}, {effort}, {style}, {forced_tools}, "
        "now(), now()) ON CONFLICT DO NOTHING",
    )
    await sql(
        migrated_url,
        f"UPDATE ai_providers SET catalog_complete = {str(complete).lower()}, "
        f"catalog_refreshed_at = now(), catalog_outcome = 'ok' WHERE id = '{provider}'",
    )


async def allowed(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    workspace: str,
    provider: str,
    migrated_url: str,
    model: str = "vendor/m1",
    **extra: Any,
) -> str:
    await listed(migrated_url, provider, model)
    created = await client.post(
        chat_models(workspace),
        headers=headers,
        json={"provider_id": provider, "model": model, **extra},
    )
    assert created.status_code == 201, created.text
    entry = str(created.json()["id"])
    made = await client.put(
        f"{chat_models(workspace)}/default", headers=headers, json={"entry_id": entry}
    )
    assert made.status_code == 200, made.text
    return entry
