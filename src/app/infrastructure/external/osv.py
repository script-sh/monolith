from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

import httpx

from src.app.application.common.ports.vulnerability_database import (
    AdvisoryRef,
    VulnerabilityDatabase,
    VulnerabilityDatabaseUnavailableError,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.domain.packages.advisories import Triple

BATCH: Final = 1000
TIMEOUT_SECONDS: Final = 20.0


class OsvClient(VulnerabilityDatabase):
    def __init__(self, base_url: str) -> None:
        self._base_url = base_url.rstrip("/")

    async def affecting(self, triples: Sequence[Triple]) -> list[list[AdvisoryRef]]:
        found: list[list[AdvisoryRef]] = []
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            for start in range(0, len(triples), BATCH):
                chunk = triples[start : start + BATCH]
                body = await self._post(
                    client,
                    "/v1/querybatch",
                    {
                        "queries": [
                            {
                                "package": {"name": triple.name, "ecosystem": triple.ecosystem},
                                "version": triple.version,
                            }
                            for triple in chunk
                        ]
                    },
                )
                results = body.get("results", [])
                if len(results) != len(chunk):
                    raise VulnerabilityDatabaseUnavailableError("results do not match queries")
                found += [
                    [
                        AdvisoryRef(id=str(vuln["id"]), modified=str(vuln.get("modified", "")))
                        for vuln in result.get("vulns", [])
                    ]
                    for result in results
                ]
        return found

    async def advisory(self, advisory_id: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            try:
                response = await client.get(f"{self._base_url}/v1/vulns/{advisory_id}")
                response.raise_for_status()
                document: Any = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise VulnerabilityDatabaseUnavailableError(type(exc).__name__) from None
        if not isinstance(document, dict):
            raise VulnerabilityDatabaseUnavailableError("advisory is not an object")
        return document

    async def _post(
        self, client: httpx.AsyncClient, path: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            response = await client.post(f"{self._base_url}{path}", json=payload)
            response.raise_for_status()
            body: Any = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise VulnerabilityDatabaseUnavailableError(type(exc).__name__) from None
        if not isinstance(body, dict):
            raise VulnerabilityDatabaseUnavailableError("answer is not an object")
        return body
