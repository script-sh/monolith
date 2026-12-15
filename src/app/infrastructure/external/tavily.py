from __future__ import annotations

from typing import Final

import httpx

from src.app.application.common.ports.web_search import (
    WebResult,
    WebSearch,
    WebSearchUnavailableError,
)

TIMEOUT_SECONDS: Final = 15.0


class DisabledWebSearch(WebSearch):
    enabled = False

    async def search(self, query: str, limit: int) -> list[WebResult]:
        raise WebSearchUnavailableError("web search is off")


class TavilySearch(WebSearch):
    enabled = True

    def __init__(self, url: str, key: str) -> None:
        self._url = url
        self._key = key

    async def search(self, query: str, limit: int) -> list[WebResult]:
        body = {
            "query": query,
            "max_results": limit,
            "search_depth": "basic",
            "include_answer": False,
            "include_raw_content": False,
            "include_images": False,
        }
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
                response = await client.post(
                    self._url, json=body, headers={"Authorization": f"Bearer {self._key}"}
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise WebSearchUnavailableError(type(error).__name__) from error
        items = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            raise WebSearchUnavailableError("unexpected answer")
        return [
            WebResult(
                title=str(item.get("title", "")),
                url=str(item.get("url", "")),
                snippet=str(item.get("content", "")),
            )
            for item in items
            if isinstance(item, dict)
        ]
