"""Pull counts, tags, search and the owner's script view, over HTTP.

The pull counter is checked through the owner API rather than the table, because what matters
is the number the owner is shown - including on the write paths that answer with a summary.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from src.app.application.playbooks.services.pull_throttle import PullThrottle
from src.app.core.errors.base import TooManyRequestsError
from src.app.infrastructure.persistence.sqlalchemy.repositories.pull_stats_repository import (
    SqlAlchemyPullCounter,
)
from tests.e2e.test_pull import PLAYBOOKS, package, publish, sign_in

if TYPE_CHECKING:
    from datetime import datetime

    import httpx

    from src.app.domain.playbooks.value_objects.identifiers import VersionId

pytestmark = pytest.mark.integration


async def create(client: httpx.AsyncClient, headers: dict[str, str], title: str) -> str:
    created = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={"title": title, "os_target": "ubuntu", "steps": [package("nginx")]},
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def playbook(client: httpx.AsyncClient, headers: dict[str, str], pid: str) -> Any:
    found = await client.get(f"{PLAYBOOKS}/{pid}", headers=headers)
    assert found.status_code == 200, found.text
    return found.json()


async def titles(client: httpx.AsyncClient, headers: dict[str, str], **query: str) -> Any:
    page = await client.get(PLAYBOOKS, headers=headers, params=query)
    assert page.status_code == 200, page.text
    body = page.json()
    return sorted(item["title"] for item in body["items"]), body["total"]


class TestCountingPulls:
    async def test_a_get_and_a_revalidation_count_and_a_head_does_not(
        self, client: httpx.AsyncClient
    ) -> None:
        """A 304 is a run from a cached copy, so it counts; a HEAD is somebody checking a link.
        Counting after the ETag comparison would miss every run behind a cache."""
        headers = await sign_in(client)
        playbook_id, version_id = await publish(client, headers)

        first = await client.get(f"/pull/{version_id}")
        cached = await client.get(
            f"/pull/{version_id}", headers={"If-None-Match": first.headers["etag"]}
        )
        assert (first.status_code, cached.status_code) == (200, 304)
        assert (await client.head(f"/pull/{version_id}")).status_code == 200

        shown = await playbook(client, headers, playbook_id)
        assert shown["pulls"]["count"] == 2
        assert shown["current_version"]["pulls"]["count"] == 2
        assert shown["pulls"]["last_pulled_at"] is not None

    async def test_refused_pulls_are_not_counted(
        self, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        headers = await sign_in(client)
        playbook_id, version_id = await publish(client, headers)
        await client.patch(
            f"{PLAYBOOKS}/{playbook_id}/access", headers=headers, json={"visibility": "private"}
        )
        assert (await client.get(f"/pull/{version_id}")).status_code == 404

        async def refuse(self: PullThrottle, *, client_ip: str | None) -> None:
            raise TooManyRequestsError("too many", 1)

        monkeypatch.setattr(PullThrottle, "check", refuse)
        assert (await client.get(f"/pull/{version_id}")).status_code == 429

        assert (await playbook(client, headers, playbook_id))["pulls"]["count"] == 0

    async def test_a_broken_counter_still_serves_the_script(
        self, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The script is what somebody is waiting on; the count is a convenience. Without the
        fail-open the route guard would turn this into a commented 500."""

        async def broken(self: SqlAlchemyPullCounter, version_id: VersionId, at: datetime) -> None:
            raise RuntimeError("stats table unavailable")

        monkeypatch.setattr(SqlAlchemyPullCounter, "record", broken)
        headers = await sign_in(client)
        _, version_id = await publish(client, headers)

        pulled = await client.get(f"/pull/{version_id}")

        assert pulled.status_code == 200
        assert "apt-get install -y -- nginx" in pulled.text

    async def test_the_playbook_total_spans_versions_and_survives_a_republish(
        self, client: httpx.AsyncClient
    ) -> None:
        headers = await sign_in(client)
        playbook_id, first_version = await publish(client, headers)
        await client.get(f"/pull/{first_version}")
        minted = await client.post(
            f"{PLAYBOOKS}/{playbook_id}/versions",
            headers=headers,
            json={"steps": [package("nginx"), package("curl")]},
        )
        assert minted.status_code == 201
        assert minted.json()["pulls"] == {"count": 0, "last_pulled_at": None}
        await client.get(f"/pull/{minted.json()['id']}")

        page = (await client.get(f"{PLAYBOOKS}/{playbook_id}/versions", headers=headers)).json()
        listed = (await client.get(PLAYBOOKS, headers=headers)).json()["items"][0]

        assert [item["pulls"]["count"] for item in page["items"]] == [1, 1]
        assert listed["pulls"]["count"] == 2
        assert listed["current_version"]["pulls"]["count"] == 1


class TestTags:
    async def test_tags_are_normalised_replaced_whole_and_leave_the_order_alone(
        self, client: httpx.AsyncClient
    ) -> None:
        """Tagging an old playbook must not float it to the top of a list ordered by
        `updated_at`; and a write that answers with a summary must show the tags just stored."""
        headers = await sign_in(client)
        playbook_id = await create(client, headers, "Older")
        await create(client, headers, "Newer")
        before = await playbook(client, headers, playbook_id)

        tagged = await client.put(
            f"{PLAYBOOKS}/{playbook_id}/tags", headers=headers, json={"tags": [" Web", "web", "db"]}
        )
        again = await client.put(
            f"{PLAYBOOKS}/{playbook_id}/tags", headers=headers, json={"tags": ["db", "web"]}
        )

        assert tagged.status_code == again.status_code == 200
        assert tagged.json()["tags"] == again.json()["tags"] == ["db", "web"]
        assert again.json()["updated_at"] == before["updated_at"]
        first = (await client.get(PLAYBOOKS, headers=headers)).json()["items"][0]
        assert first["title"] == "Newer"

        renamed = await client.patch(
            f"{PLAYBOOKS}/{playbook_id}", headers=headers, json={"title": "Older, renamed"}
        )
        assert renamed.json()["tags"] == ["db", "web"]

        cleared = await client.put(
            f"{PLAYBOOKS}/{playbook_id}/tags", headers=headers, json={"tags": []}
        )
        assert cleared.json()["tags"] == []

    async def test_an_invalid_tag_is_refused_and_writes_nothing(
        self, client: httpx.AsyncClient
    ) -> None:
        headers = await sign_in(client)
        playbook_id = await create(client, headers, "Tagged")
        await client.put(f"{PLAYBOOKS}/{playbook_id}/tags", headers=headers, json={"tags": ["ok"]})

        refused = await client.put(
            f"{PLAYBOOKS}/{playbook_id}/tags", headers=headers, json={"tags": ["new", "not ok"]}
        )

        assert refused.status_code == 422
        assert refused.json()["error"]["code"] == "invalid_tag"
        assert (await playbook(client, headers, playbook_id))["tags"] == ["ok"]

    async def test_the_tag_list_counts_only_the_callers_live_playbooks(
        self, client: httpx.AsyncClient
    ) -> None:
        headers = await sign_in(client)
        stranger = await sign_in(client, email="other@example.com", username="stranger")
        kept = await create(client, headers, "Kept")
        gone = await create(client, headers, "Gone")
        theirs = await create(client, stranger, "Theirs")
        for owner, pid, tags in (
            (headers, kept, ["web", "db"]),
            (headers, gone, ["web"]),
            (stranger, theirs, ["web", "secret"]),
        ):
            await client.put(f"{PLAYBOOKS}/{pid}/tags", headers=owner, json={"tags": tags})
        await client.post(
            f"{PLAYBOOKS}/{gone}/delete", headers=headers, json={"confirm_title": "Gone"}
        )

        listed = await client.get("/api/v1/tags", headers=headers)

        assert listed.json() == {"items": [{"tag": "db", "count": 1}, {"tag": "web", "count": 1}]}


class TestSearch:
    async def test_wildcards_in_a_query_match_themselves(self, client: httpx.AsyncClient) -> None:
        """Unescaped, `%` matches every title and `_` any one character - a search box that
        quietly returns everything for a percent sign."""
        headers = await sign_in(client)
        for title in ("100% uptime", "100 uptime", "my_box", "myXbox"):
            await create(client, headers, title)

        assert await titles(client, headers, q="0%") == (["100% uptime"], 1)
        assert await titles(client, headers, q="Y_B") == (["my_box"], 1)

    async def test_the_query_and_the_tag_must_both_hold(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)
        web_nginx = await create(client, headers, "Nginx edge")
        await create(client, headers, "Nginx lab")
        web_redis = await create(client, headers, "Redis")
        for pid in (web_nginx, web_redis):
            await client.put(f"{PLAYBOOKS}/{pid}/tags", headers=headers, json={"tags": ["web"]})

        assert await titles(client, headers, q="nginx", tag="web") == (["Nginx edge"], 1)
        assert await titles(client, headers, tag="web") == (["Nginx edge", "Redis"], 2)


class TestScriptView:
    async def test_the_owner_sees_exactly_the_bytes_pull_serves(
        self, client: httpx.AsyncClient
    ) -> None:
        headers = await sign_in(client)
        _, version_id = await publish(client, headers)

        shown = await client.get(f"/api/v1/versions/{version_id}/script", headers=headers)
        pulled = await client.get(f"/pull/{version_id}")

        assert shown.status_code == 200
        assert shown.json()["script"] == pulled.text
        assert f'"{shown.json()["content_hash"]}"' == pulled.headers["etag"]
        assert shown.json()["byte_size"] == len(pulled.content)

    async def test_a_stranger_is_refused_and_a_pre_gate_version_has_nothing_to_show(
        self, client: httpx.AsyncClient, migrated_url: str
    ) -> None:
        headers = await sign_in(client)
        _, version_id = await publish(client, headers)
        stranger = await sign_in(client, email="other@example.com", username="stranger")

        refused = await client.get(f"/api/v1/versions/{version_id}/script", headers=stranger)
        assert refused.status_code == 403

        engine = create_async_engine(migrated_url)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text("DELETE FROM compiled_scripts WHERE version_id = :v"),
                    {"v": UUID(version_id)},
                )
        finally:
            await engine.dispose()

        missing = await client.get(f"/api/v1/versions/{version_id}/script", headers=headers)
        assert missing.status_code == 409
        assert missing.json()["error"]["code"] == "version_not_compiled"
